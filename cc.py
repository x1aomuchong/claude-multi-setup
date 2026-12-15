#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cc — Claude Code 多 API 端点 / 多模型切换器

特点：
  * 配置文件 ~/.claude/providers.json 统一保存多个 Anthropic 兼容端点及密钥
  * 启动一个本地轻量级 Anthropic Messages 路由（127.0.0.1），按请求里的 model
    别名转发到对应端点，并替换为该端点的密钥
  * 会话内 /model 可直接切换最多 4 个预设槽位（opus/fable/sonnet/haiku）+ 当前模型
  * `claude` 命令本身也可通过包装脚本自动走这套路由
"""
from __future__ import annotations

import argparse
import base64
import http.client
import http.server
import json
import os
import re
import secrets
import shlex
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.1.0"
DEFAULT_PORT = 17890
SLOT_ORDER = ["opus", "fable", "sonnet", "haiku"]

# Claude Code 自带的子命令，这些不需要 router/profile，直接透传给真实二进制
BYPASS_SUBCOMMANDS = {
    "accept-program", "agents", "attach", "auth", "auto-mode", "doctor",
    "gateway", "import", "install", "logs", "mcp", "plugin", "plugins",
    "purge", "respawn", "rm", "setup-token", "stop", "kill", "ultrareview",
    "update", "upgrade",
}

HELP_TEXT = """\
claude-multi (短命令 cm) — Claude Code 多端点 / 多模型启动器

用法:
  claude [Claude Code 参数...]        用默认模型启动（自动走本地多端点路由）
  cm [Claude Code 参数...]            同上（claude-multi 与 cm 等价）
  cm <provider>:<model> [参数...]     指定路由启动，例如: cm kimi:kimi-k3.1-pro
  cm pick                             交互式选择模型后启动
  cm list                             查看端点、模型、/model 快捷槽位
  cm use [route]                      查看或设置默认路由
  cm slot [槽位] [route|auto]         查看/设置 /model 菜单槽位 (opus/fable/sonnet/haiku)
  cm add <name> --key KEY [选项]      添加/更新端点（支持 anthropic / openai-chat / openai-responses）
  cm test [route]                     用最小请求测试某个端点是否可用
  cm templates [protocol|名称]        列出内置端点模板（Anthropic / OpenAI Chat / Responses）
  cm router status|start|stop|restart 管理本地路由进程
  cm edit                             用 $EDITOR 编辑 providers.json
  cm help                             显示本帮助

会话内切换模型:
  /model                              在 Claude Code 里直接选择快捷槽位（跨端点）
  claude --model <route>              启动时指定路由，如 --model deepseek:deepseek-v4-pro
  cm <route> -c                       以新路由继续最近一次对话

配置文件: ~/.claude/providers.json （600 权限，包含各端点 API Key）
路由日志: ~/.claude/logs/cc-router.log
"""
# 内置模板（支持 Anthropic Messages / OpenAI Chat Completions / OpenAI Responses），
# 可用 `cm add <name> --key KEY` 快速添加，也可用 `--base-url` / `--model` / `--protocol` 覆盖。
# 模型列表只是起点，可随时编辑 providers.json。
TEMPLATES = {'deepseek': {'name': 'DeepSeek',
              'base_url': 'https://api.deepseek.com/anthropic',
              'auth_type': 'bearer',
              'models': [('deepseek-flash', 'DeepSeek Flash'), ('deepseek-v4-pro', 'DeepSeek V4 Pro')],
              'protocol': 'anthropic'},
 'kimi': {'name': 'Kimi (Moonshot)',
          'base_url': 'https://api.moonshot.cn/anthropic',
          'auth_type': 'bearer',
          'models': [('kimi-k3.1-pro', 'Kimi K3.1 Pro'),
                     ('kimi-k3.1-pro-highspeed', 'Kimi K3.1 Pro Highspeed'),
                     ('kimi-k3', 'Kimi K3'),
                     ('kimi-k2.7-code', 'Kimi K2.7 Code'),
                     ('kimi-k2.6', 'Kimi K2.6'),
                     ('k3', 'K3'),
                     ('k3-256k', 'K3 256k')],
          'protocol': 'anthropic'},
 'glm': {'name': '智谱 BigModel',
         'base_url': 'https://open.bigmodel.cn/api/anthropic',
         'auth_type': 'bearer',
         'models': [('GLM-5.3', 'GLM-5.3'), ('GLM-5.3-Flash', 'GLM-5.3-Flash')],
         'protocol': 'anthropic'},
 'zai': {'name': 'Z.ai Coding Plan',
         'base_url': 'https://api.z.ai/api/anthropic',
         'auth_type': 'bearer',
         'models': [('GLM-5.3', 'GLM-5.3'), ('GLM-5.3-Flash', 'GLM-5.3-Flash')],
         'protocol': 'anthropic'},
 'minimax': {'name': 'MiniMax',
             'base_url': 'https://api.minimaxi.com/anthropic',
             'auth_type': 'bearer',
             'models': [('MiniMax-M3.1-Flash', 'MiniMax M3.1 Flash'),
                        ('MiniMax-M3', 'MiniMax M3'),
                        ('MiniMax-M2.7', 'MiniMax M2.7'),
                        ('MiniMax-M2.7-highspeed', 'MiniMax M2.7 Highspeed'),
                        ('MiniMax-M2.5', 'MiniMax M2.5'),
                        ('MiniMax-M2.5-highspeed', 'MiniMax M2.5 Highspeed')],
             'protocol': 'anthropic'},
 'qwen': {'name': '阿里云百炼 Qwen',
          'base_url': 'https://dashscope.aliyuncs.com/apps/anthropic',
          'auth_type': 'bearer',
          'models': [('qwen3.8-max', 'Qwen3.8 Max'),
                     ('qwen3.8-flash', 'Qwen3.8 Flash'),
                     ('qwen3.7-max', 'Qwen3.7 Max'),
                     ('qwen3.7-plus', 'Qwen3.7 Plus'),
                     ('qwen3.7-flash', 'Qwen3.7 Flash'),
                     ('qwen3.6-plus', 'Qwen3.6 Plus'),
                     ('qwen3.6-flash', 'Qwen3.6 Flash'),
                     ('qwen-plus', 'Qwen Plus'),
                     ('qwen-flash', 'Qwen Flash')],
          'protocol': 'anthropic'},
 'mimo': {'name': '小米 MiMo',
          'base_url': 'https://api.xiaomimimo.com/anthropic',
          'auth_type': 'bearer',
          'models': [('mimo-v2.6-pro', 'MiMo V2.6 Pro'),
                     ('mimo-v2.6-flash', 'MiMo V2.6 Flash'),
                     ('mimo-v2.5-pro', 'MiMo V2.5 Pro'),
                     ('mimo-v2.5', 'MiMo V2.5')],
          'protocol': 'anthropic'},
 'opencode-go': {'name': 'OpenCode Go (Anthropic)',
                 'base_url': 'https://opencode.ai/zen/go',
                 'auth_type': 'bearer',
                 'models': [('minimax-m3', 'MiniMax M3'),
                            ('qwen3.8-max', 'Qwen3.8 Max'),
                            ('qwen3.8-flash', 'Qwen3.8 Flash'),
                            ('claude-haiku-5-5', 'Claude Haiku 5.5'),
                            ('minimax-m2.7', 'MiniMax M2.7'),
                            ('minimax-m2.5', 'MiniMax M2.5'),
                            ('qwen3.7-max', 'Qwen3.7 Max'),
                            ('qwen3.7-plus', 'Qwen3.7 Plus'),
                            ('qwen3.6-plus', 'Qwen3.6 Plus')],
                 'protocol': 'anthropic'},
 'opencode-zen': {'name': 'OpenCode Zen (Anthropic)',
                  'base_url': 'https://opencode.ai/zen',
                  'auth_type': 'bearer',
                  'models': [('claude-fable-5-1', 'Claude Fable 5.1'),
                             ('claude-opus-5-5', 'Claude Opus 5.5'),
                             ('claude-sonnet-5-5', 'Claude Sonnet 5.5'),
                             ('claude-haiku-5-5', 'Claude Haiku 5.5'),
                             ('claude-fable-5', 'Claude Fable 5'),
                             ('claude-opus-5', 'Claude Opus 5'),
                             ('claude-sonnet-5', 'Claude Sonnet 5'),
                             ('claude-haiku-4-5', 'Claude Haiku 4.5'),
                             ('claude-opus-4-8', 'Claude Opus 4.8'),
                             ('claude-opus-4-7', 'Claude Opus 4.7'),
                             ('claude-opus-4-6', 'Claude Opus 4.6'),
                             ('claude-opus-4-5', 'Claude Opus 4.5'),
                             ('claude-sonnet-4-6', 'Claude Sonnet 4.6'),
                             ('claude-sonnet-4-5', 'Claude Sonnet 4.5'),
                             ('qwen3.7-max', 'Qwen3.7 Max'),
                             ('qwen3.7-plus', 'Qwen3.7 Plus'),
                             ('qwen3.6-plus', 'Qwen3.6 Plus'),
                             ('qwen3.5-plus', 'Qwen3.5 Plus')],
                  'protocol': 'anthropic'},
 'anthropic': {'name': 'Anthropic 官方',
               'base_url': 'https://api.anthropic.com',
               'auth_type': 'x-api-key',
               'models': [('claude-fable-5-1', 'Claude Fable 5.1'),
                          ('claude-opus-5-5', 'Claude Opus 5.5'),
                          ('claude-sonnet-5-5', 'Claude Sonnet 5.5'),
                          ('claude-haiku-5-5', 'Claude Haiku 5.5'),
                          ('claude-fable-5', 'Claude Fable 5'),
                          ('claude-opus-5', 'Claude Opus 5'),
                          ('claude-sonnet-5', 'Claude Sonnet 5'),
                          ('claude-haiku-4-5-20251001', 'Claude Haiku 4.5')],
               'protocol': 'anthropic'},
 'openrouter': {'name': 'OpenRouter',
                'base_url': 'https://openrouter.ai/api',
                'auth_type': 'bearer',
                'models': [('anthropic/claude-opus-5.5', 'Claude Opus 5.5'),
                           ('anthropic/claude-sonnet-5.5', 'Claude Sonnet 5.5'),
                           ('anthropic/claude-fable-5.1', 'Claude Fable 5.1'),
                           ('openai/gpt-6-astra', 'GPT-6 Astra'),
                           ('openai/gpt-6.1-sol', 'GPT-6.1 Sol'),
                           ('google/gemini-3.5-pro', 'Gemini 3.5 Pro'),
                           ('deepseek/deepseek-v4-pro', 'DeepSeek V4 Pro'),
                           ('moonshotai/kimi-k3.1-pro', 'Kimi K3.1 Pro'),
                           ('z-ai/glm-5.3', 'GLM-5.3'),
                           ('qwen/qwen3.8-max', 'Qwen3.8 Max'),
                           ('x-ai/grok-4.7', 'Grok 4.7'),
                           ('minimax/minimax-m3', 'MiniMax M3')],
                'protocol': 'anthropic'},
 'minimax-cn': {'name': 'MiniMax M Plan (中国)',
                'protocol': 'anthropic',
                'base_url': 'https://api.minimax.cn/anthropic',
                'auth_type': 'bearer',
                'models': [('MiniMax-M3.1-Flash', 'MiniMax M3.1 Flash'),
                           ('MiniMax-M3.1-Flash-Preview', 'MiniMax M3.1 Flash Preview')]},
 'volcengine': {'name': '火山方舟 Volcano Ark',
                'protocol': 'anthropic',
                'base_url': 'https://ark.cn-beijing.volces.com/api/compatible',
                'auth_type': 'bearer',
                'models': ['doubao-seed-evolving',
                           'doubao-seed-2-1-pro-260915',
                           'doubao-seed-2-1-lite-260915',
                           'doubao-seed-2-1-turbo-260628']},
 'volcengine-coding': {'name': '火山方舟 Coding Plan',
                       'protocol': 'anthropic',
                       'base_url': 'https://ark.cn-beijing.volces.com/api/coding',
                       'auth_type': 'bearer',
                       'models': ['doubao-seed-2.1-pro', 'doubao-seed-2.1-lite']},
 'stepfun': {'name': 'StepFun 阶跃星辰',
             'protocol': 'anthropic',
             'base_url': 'https://api.stepfun.com',
             'auth_type': 'bearer',
             'models': ['step-5-preview', 'step-3.7-flash']},
 'deepseek-openai': {'name': 'DeepSeek (OpenAI Chat)',
                     'protocol': 'openai-chat',
                     'base_url': 'https://api.deepseek.com/v1',
                     'auth_type': 'bearer',
                     'models': ['deepseek-flash', 'deepseek-v4-pro']},
 'kimi-openai': {'name': 'Kimi (OpenAI Chat)',
                 'protocol': 'openai-chat',
                 'base_url': 'https://api.moonshot.cn/v1',
                 'auth_type': 'bearer',
                 'models': ['kimi-k3.1-pro',
                            'kimi-k3.1-pro-highspeed',
                            'kimi-k3',
                            'kimi-k2.7-code',
                            'kimi-k2.6',
                            'k3',
                            'k3-256k']},
 'kimi-code': {'name': 'Kimi Code (OpenAI Chat)',
               'protocol': 'openai-chat',
               'base_url': 'https://api.kimi.com/coding/v1',
               'auth_type': 'bearer',
               'models': ['k3.1-pro',
                          'k3.1-pro-highspeed',
                          'k3',
                          'k3-256k',
                          'kimi-for-coding',
                          'kimi-for-coding-highspeed']},
 'glm-openai': {'name': '智谱 BigModel (OpenAI Chat)',
                'protocol': 'openai-chat',
                'base_url': 'https://open.bigmodel.cn/api/paas/v4',
                'auth_type': 'bearer',
                'models': ['GLM-5.3',
                           'GLM-5.3-Flash',
                           'glm-5.3-flashx',
                           'GLM-5V-Turbo',
                           'GLM-5.1',
                           'GLM-5.1-Highspeed',
                           'GLM-5',
                           'GLM-5-Turbo',
                           'GLM-4.7',
                           'GLM-4.7-FlashX',
                           'GLM-4.7-Flash',
                           'GLM-4.6',
                           'GLM-4.5-Air',
                           'GLM-4.5',
                           'GLM-4.6V',
                           'GLM-4.6V-Flash']},
 'zai-openai': {'name': 'Z.ai (OpenAI Chat)',
                'protocol': 'openai-chat',
                'base_url': 'https://api.z.ai/api/paas/v4',
                'auth_type': 'bearer',
                'models': ['GLM-5.3',
                           'GLM-5.3-Flash',
                           'glm-5.3-flashx',
                           'GLM-5V-Turbo',
                           'GLM-5.1',
                           'GLM-5.1-Highspeed',
                           'GLM-5',
                           'GLM-5-Turbo',
                           'GLM-4.7',
                           'GLM-4.7-FlashX',
                           'GLM-4.7-Flash',
                           'GLM-4.6',
                           'GLM-4.5-Air',
                           'GLM-4.5',
                           'GLM-4.6V',
                           'GLM-4.6V-Flash']},
 'qwen-openai': {'name': '阿里云百炼 Qwen (OpenAI Chat)',
                 'protocol': 'openai-chat',
                 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                 'auth_type': 'bearer',
                 'models': ['qwen3.8-max',
                            'qwen3.8-flash',
                            'qwen3.7-max',
                            'qwen3.7-plus',
                            'qwen3.7-flash',
                            'qwen3.6-plus',
                            'qwen3.6-flash',
                            'qwen3.5-plus',
                            'qwen3.5-flash',
                            'qwen3-max',
                            'qwen-plus',
                            'qwen-flash',
                            'qwen3-vl-plus']},
 'qwen-intl': {'name': '阿里云百炼 Qwen 国际 (OpenAI Chat)',
               'protocol': 'openai-chat',
               'base_url': 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
               'auth_type': 'bearer',
               'models': ['qwen3.8-max',
                          'qwen3.8-flash',
                          'qwen3.8-omni-flash',
                          'qwen3.7-max',
                          'qwen3.7-plus',
                          'qwen3.7-flash',
                          'qwen3.6-plus',
                          'qwen3.6-flash',
                          'qwen3.5-plus',
                          'qwen3.5-flash',
                          'qwen3-max',
                          'qwen-plus',
                          'qwen-flash',
                          'qwen3-vl-plus']},
 'qwen-coding-plan': {'name': '阿里云 Coding Plan (OpenAI Chat)',
                      'protocol': 'openai-chat',
                      'base_url': 'https://coding.dashscope.aliyuncs.com/v1',
                      'auth_type': 'bearer',
                      'models': ['qwen3.7-plus']},
 'tencent-tokenhub': {'name': '腾讯 TokenHub (OpenAI Chat)',
                      'protocol': 'openai-chat',
                      'base_url': 'https://tokenhub.tencentmaas.com/v1',
                      'auth_type': 'bearer',
                      'models': ['hy3', 'hy4-preview']},
 'tencent-tokenhub-intl': {'name': '腾讯 TokenHub 国际 (OpenAI Chat)',
                           'protocol': 'openai-chat',
                           'base_url': 'https://tokenhub-intl.tencentmaas.com/v1',
                           'auth_type': 'bearer',
                           'models': ['hy3', 'hy4-preview']},
 'siliconflow': {'name': '硅基流动 SiliconFlow',
                 'protocol': 'openai-chat',
                 'base_url': 'https://api.siliconflow.cn/v1',
                 'auth_type': 'bearer',
                 'models': ['zai-org/GLM-5.3', 'deepseek-ai/DeepSeek-V4-Flash', 'moonshotai/Kimi-K2.7-Code']},
 'opencode-go-chat': {'name': 'OpenCode Go (OpenAI Chat)',
                      'protocol': 'openai-chat',
                      'base_url': 'https://opencode.ai/zen/go/v1',
                      'auth_type': 'bearer',
                      'models': ['minimax-m3.1-flash',
                                 'kimi-k3.1-pro',
                                 'glm-5.3-flash',
                                 'glm-5.3',
                                 'kimi-k3',
                                 'kimi-k2.7-code',
                                 'deepseek-v4.1-flash',
                                 'deepseek-v4-pro',
                                 'mimo-v2.6-pro',
                                 'mimo-v2.6-flash',
                                 'mimo-v2.5',
                                 'mimo-v2.5-pro',
                                 'glm-5.2',
                                 'glm-5.1',
                                 'kimi-k2.6',
                                 'deepseek-v4-flash',
                                 'deepseek-v4-flash-vision-exp',
                                 'hy4-preview',
                                 'hy3']},
 'opencode-zen-chat': {'name': 'OpenCode Zen (OpenAI Chat)',
                       'protocol': 'openai-chat',
                       'base_url': 'https://opencode.ai/zen/v1',
                       'auth_type': 'bearer',
                       'models': ['kimi-k3',
                                  'minimax-m3',
                                  'deepseek-v4-pro',
                                  'glm-5.2',
                                  'big-pickle',
                                  'mimo-v2.5-free',
                                  'hy3-free',
                                  'ling-3.0-flash-fin-free',
                                  'nemotron-3-ultra-free',
                                  'muse-spark-1.2-contributor-free',
                                  'mimo-v2.6-flash-free',
                                  'minimax-m2.7',
                                  'deepseek-v4-flash',
                                  'glm-5.1',
                                  'nemotron-3.5-lightning-free']},
 'openai-chat': {'name': 'OpenAI (Chat Completions)',
                 'protocol': 'openai-chat',
                 'base_url': 'https://api.openai.com/v1',
                 'auth_type': 'bearer',
                 'models': ['gpt-6-astra',
                            'gpt-5.6-terra',
                            'gpt-6.1-sol',
                            'gpt-6.1-terra',
                            'gpt-6-luna',
                            'gpt-5.6-sol',
                            'gpt-5.6-luna',
                            'gpt-5.6',
                            'gpt-5.4',
                            'gpt-5.4-pro',
                            'gpt-5.4-mini',
                            'gpt-5.4-nano',
                            'gpt-5.3-codex'],
                 'map_effort': True,
                 'max_tokens_field': 'max_completion_tokens'},
 'openrouter-chat': {'name': 'OpenRouter (OpenAI Chat)',
                     'protocol': 'openai-chat',
                     'base_url': 'https://openrouter.ai/api/v1',
                     'auth_type': 'bearer',
                     'models': ['anthropic/claude-opus-5.5',
                                'anthropic/claude-sonnet-5.5',
                                'anthropic/claude-fable-5.1',
                                'openai/gpt-6-astra',
                                'openai/gpt-6.1-sol',
                                'deepseek/deepseek-v4-pro',
                                'moonshotai/kimi-k3.1-pro',
                                'z-ai/glm-5.3',
                                'qwen/qwen3.8-max',
                                'x-ai/grok-4.7',
                                'minimax/minimax-m3',
                                'xiaomi/mimo-v2.6-pro']},
 'gemini': {'name': 'Google Gemini (OpenAI 兼容)',
            'protocol': 'openai-chat',
            'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
            'auth_type': 'bearer',
            'models': ['gemini-3.5-pro',
                       'gemini-3.5-flash',
                       'gemini-3-pro',
                       'gemini-2.5-pro',
                       'gemini-2.5-flash']},
 'groq': {'name': 'Groq',
          'protocol': 'openai-chat',
          'base_url': 'https://api.groq.com/openai/v1',
          'auth_type': 'bearer',
          'models': ['llama-3.3-70b-versatile',
                     'openai/gpt-oss-120b',
                     'openai/gpt-oss-20b',
                     'moonshotai/kimi-k2-instruct']},
 'mistral': {'name': 'Mistral AI',
             'protocol': 'openai-chat',
             'base_url': 'https://api.mistral.ai/v1',
             'auth_type': 'bearer',
             'models': ['mistral-large-latest',
                        'mistral-medium-latest',
                        'mistral-small-latest',
                        'codestral-latest']},
 'together': {'name': 'Together AI',
              'protocol': 'openai-chat',
              'base_url': 'https://api.together.xyz/v1',
              'auth_type': 'bearer',
              'models': []},
 'fireworks': {'name': 'Fireworks AI',
               'protocol': 'openai-chat',
               'base_url': 'https://api.fireworks.ai/inference/v1',
               'auth_type': 'bearer',
               'models': []},
 'deepinfra': {'name': 'DeepInfra',
               'protocol': 'openai-chat',
               'base_url': 'https://api.deepinfra.com/v1/openai',
               'auth_type': 'bearer',
               'models': []},
 'cerebras': {'name': 'Cerebras',
              'protocol': 'openai-chat',
              'base_url': 'https://api.cerebras.ai/v1',
              'auth_type': 'bearer',
              'models': []},
 'nebius': {'name': 'Nebius AI Studio',
            'protocol': 'openai-chat',
            'base_url': 'https://api.studio.nebius.com/v1',
            'auth_type': 'bearer',
            'models': []},
 'ollama': {'name': 'Ollama (本地)',
            'protocol': 'openai-chat',
            'base_url': 'http://127.0.0.1:11434/v1',
            'auth_type': 'none',
            'models': []},
 'lmstudio': {'name': 'LM Studio (本地)',
              'protocol': 'openai-chat',
              'base_url': 'http://127.0.0.1:1234/v1',
              'auth_type': 'none',
              'models': []},
 'vllm': {'name': 'vLLM (本地)',
          'protocol': 'openai-chat',
          'base_url': 'http://127.0.0.1:8000/v1',
          'auth_type': 'none',
          'models': []},
 'llamacpp': {'name': 'llama.cpp server (本地)',
              'protocol': 'openai-chat',
              'base_url': 'http://127.0.0.1:8080/v1',
              'auth_type': 'none',
              'models': []},
 'azure': {'name': 'Azure OpenAI (OpenAI 兼容)',
           'protocol': 'openai-chat',
           'base_url': 'https://YOUR-RESOURCE.openai.azure.com/openai/v1',
           'auth_type': 'api-key',
           'models': []},
 'openai': {'name': 'OpenAI (Responses)',
            'protocol': 'openai-responses',
            'base_url': 'https://api.openai.com/v1',
            'auth_type': 'bearer',
            'models': ['gpt-6-astra',
                       'gpt-5.6-terra',
                       'gpt-6.1-sol',
                       'gpt-6.1-terra',
                       'gpt-6-luna',
                       'gpt-5.6-sol',
                       'gpt-5.6-luna',
                       'gpt-5.6',
                       'gpt-5.4',
                       'gpt-5.4-pro',
                       'gpt-5.4-mini',
                       'gpt-5.4-nano',
                       'gpt-5.3-codex'],
            'map_effort': True},
 'xai': {'name': 'xAI Grok (Responses)',
         'protocol': 'openai-responses',
         'base_url': 'https://api.x.ai/v1',
         'auth_type': 'bearer',
         'models': ['grok-build-0.1', 'grok-4.7', 'grok-4.6', 'grok-4.3'],
         'map_effort': True},
 'opencode-go-responses': {'name': 'OpenCode Go (Responses)',
                           'protocol': 'openai-responses',
                           'base_url': 'https://opencode.ai/zen/go/v1',
                           'auth_type': 'bearer',
                           'models': ['gpt-6-luna', 'grok-4.7', 'gpt-5.6-luna', 'grok-4.6']},
 'opencode-zen-responses': {'name': 'OpenCode Zen (Responses)',
                            'protocol': 'openai-responses',
                            'base_url': 'https://opencode.ai/zen/v1',
                            'auth_type': 'bearer',
                            'models': ['gpt-6-astra',
                                       'gpt-6.1-sol',
                                       'gpt-6-luna',
                                       'grok-4.7',
                                       'gpt-5.6-sol',
                                       'gpt-5.6-terra',
                                       'gpt-5.6-luna',
                                       'gpt-5.5',
                                       'gpt-5.5-pro',
                                       'gpt-5.4',
                                       'gpt-5.4-pro',
                                       'gpt-5.4-mini',
                                       'gpt-5.4-nano',
                                       'gpt-5.3-codex',
                                       'gpt-5.3-codex-spark',
                                       'gpt-5.2',
                                       'gpt-5.1']}}


class CCError(Exception):
    pass


# ---------------------------------------------------------------------------
# 路径 / 基础工具
# ---------------------------------------------------------------------------

def config_path() -> str:
    p = os.environ.get("CC_PROVIDERS_FILE") or os.path.join(
        os.path.expanduser("~"), ".claude", "providers.json"
    )
    return os.path.abspath(os.path.expanduser(p))


def token_path() -> str:
    p = os.environ.get("CC_ROUTER_TOKEN_FILE") or os.path.join(
        os.path.expanduser("~"), ".claude", "cc-router.token"
    )
    return os.path.abspath(os.path.expanduser(p))


def log_path() -> str:
    p = os.environ.get("CC_ROUTER_LOG") or os.path.join(
        os.path.expanduser("~"), ".claude", "logs", "cc-router.log"
    )
    return os.path.abspath(os.path.expanduser(p))


def ensure_token_file() -> str:
    path = token_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return tok


def parse_model_spec(spec: str, desc: str = ""):
    """--model 规格: [key=]upstream[|显示名]"""
    label = None
    s = spec
    if "|" in s:
        s, label = s.split("|", 1)
    if "=" in s:
        key, upstream = s.split("=", 1)
        key, upstream = key.strip(), upstream.strip()
    else:
        key = upstream = s.strip()
    if not key or not upstream:
        raise CCError(f"无效的模型规格: {spec!r}")
    return key, {
        "model": upstream,
        "label": (label.strip() if label and label.strip() else key),
        "description": desc,
    }


# ---------------------------------------------------------------------------
# 配置加载与路由解析
# ---------------------------------------------------------------------------

PROTOCOLS = ("anthropic", "openai-chat", "openai-responses")

_PROTOCOL_ALIASES = {
    "anthropic": "anthropic",
    "anthropic-messages": "anthropic",
    "anthropic_messages": "anthropic",
    "claude": "anthropic",
    "openai": "openai-chat",
    "openai-chat": "openai-chat",
    "openai-chat-completions": "openai-chat",
    "openai_chat": "openai-chat",
    "chat": "openai-chat",
    "chat-completions": "openai-chat",
    "openai-responses": "openai-responses",
    "openai-responses-api": "openai-responses",
    "openai_responses": "openai-responses",
    "responses": "openai-responses",
    "response": "openai-responses",
}


def normalize_protocol(value, default: str = "anthropic") -> str:
    if value is None or str(value).strip() == "":
        return default
    key = str(value).strip().lower()
    if key not in _PROTOCOL_ALIASES:
        raise CCError(
            f"未知 protocol/api_type: {value!r}（可用: anthropic / openai-chat / openai-responses）"
        )
    return _PROTOCOL_ALIASES[key]


def load_config(path: str | None = None) -> dict:
    path = os.path.abspath(os.path.expanduser(path or config_path()))
    if not os.path.exists(path):
        raise CCError(
            f"找不到配置文件 {path}\n"
            "可以先运行 `cm add <name> --key KEY ...` 创建，或手动编辑该文件（参考 `cm help` / `cm templates`）。"
        )
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        raise CCError(f"读取配置失败 {path}: {e}")
    if not isinstance(raw, dict):
        raise CCError(f"配置格式错误 {path}: 顶层应为 JSON 对象")

    prov_raw = raw.get("providers")
    if not isinstance(prov_raw, dict) or not prov_raw:
        raise CCError(f"配置 {path} 中没有 providers")

    providers = {}
    routes = {}
    for pid, p in prov_raw.items():
        if not isinstance(p, dict):
            continue
        pid = str(pid)
        base_url = str(p.get("base_url") or p.get("baseUrl") or "").strip()
        if not base_url:
            raise CCError(f"provider {pid!r} 缺少 base_url")
        api_key = str(p.get("api_key") or p.get("auth_token") or p.get("key") or "")
        auth_type = str(p.get("auth_type") or p.get("auth") or "bearer").lower()
        headers = p.get("headers") if isinstance(p.get("headers"), dict) else {}
        try:
            timeout = float(p.get("timeout", 900))
        except Exception:
            timeout = 900.0
        protocol = normalize_protocol(
            p.get("protocol")
            if p.get("protocol") is not None
            else (
                p.get("api_type")
                if p.get("api_type") is not None
                else (p.get("api") if p.get("api") is not None else p.get("wire_api"))
            ),
            "anthropic",
        )
        extra_body = p.get("extra_body") if isinstance(p.get("extra_body"), dict) else {}
        raw_emit = p.get("emit_thinking", True)
        emit_thinking = False if raw_emit is False or str(raw_emit).lower() in ("false", "0", "no", "off") else True
        raw_stream_opts = p.get("stream_options", True)
        stream_options = not (raw_stream_opts is False or str(raw_stream_opts).lower() in ("false", "0", "no", "off"))
        store_val = p.get("store", False)
        store = bool(store_val) and str(store_val).lower() not in ("false", "0", "no", "off")
        map_effort_val = p.get("map_effort", False)
        map_effort = bool(map_effort_val) and str(map_effort_val).lower() not in ("false", "0", "no", "off")
        reasoning_effort = p.get("reasoning_effort")
        if reasoning_effort is not None:
            reasoning_effort = str(reasoning_effort).strip() or None
        max_tokens_field = str(p.get("max_tokens_field") or "").strip()
        if not max_tokens_field:
            max_tokens_field = "max_completion_tokens" if protocol == "openai-responses" else "max_tokens"
        auth_header = str(p.get("auth_header") or "").strip()
        auth_prefix = str(p.get("auth_prefix") or "")

        models_raw = p.get("models")
        if models_raw is None:
            models_raw = [p["model"]] if p.get("model") else []
        if isinstance(models_raw, dict):
            items = list(models_raw.items())
        elif isinstance(models_raw, list):
            items = []
            for m in models_raw:
                if isinstance(m, str):
                    items.append((m, {}))
                elif isinstance(m, dict):
                    k = m.get("key") or m.get("id") or m.get("model")
                    if k:
                        items.append((k, m))
        else:
            raise CCError(f"provider {pid!r} 的 models 格式错误")

        norm_models = {}
        for mk, mv in items:
            if not mk:
                continue
            mk = str(mk)
            if isinstance(mv, str):
                mv = {"model": mv}
            elif not isinstance(mv, dict):
                mv = {}
            upstream = str(mv.get("model") or mv.get("id") or mk)
            label = str(mv.get("label") or mv.get("name") or mk)
            desc = str(mv.get("description") or p.get("name") or pid)
            suffix = str(mv.get("suffix") or "")
            if not suffix and mv.get("context"):
                c = str(mv["context"]).strip()
                if c:
                    suffix = c if c.startswith("[") else f"[{c}]"
            norm_models[mk] = {
                "key": mk,
                "model": upstream,
                "label": label,
                "description": desc,
                "suffix": suffix,
            }

        provider = {
            "id": pid,
            "name": str(p.get("name") or pid),
            "protocol": protocol,
            "base_url": base_url,
            "api_key": api_key,
            "auth_type": auth_type,
            "headers": headers,
            "timeout": timeout,
            "max_tokens_field": max_tokens_field,
            "stream_options": stream_options,
            "extra_body": extra_body,
            "emit_thinking": emit_thinking,
            "map_effort": map_effort,
            "reasoning_effort": reasoning_effort,
            "store": store,
            "auth_header": auth_header,
            "auth_prefix": auth_prefix,
            "models": norm_models,
        }
        providers[pid] = provider
        for mk, m in norm_models.items():
            alias = f"{pid}:{mk}"
            routes[alias] = {
                "alias": alias,
                "provider": provider,
                "key": mk,
                "upstream": m["model"],
                "label": m["label"],
                "description": m["description"],
                "suffix": m["suffix"],
            }

    if not routes:
        raise CCError(f"配置 {path} 中没有任何模型")

    cfg = {
        "raw": raw,
        "path": path,
        "providers": providers,
        "routes": routes,
        "slots_raw": raw.get("slots") if isinstance(raw.get("slots"), dict) else {},
        "subagent_raw": raw.get("subagent"),
        "router_port": int(raw.get("router_port") or DEFAULT_PORT),
        "default": None,
    }

    default_spec = raw.get("default")
    if default_spec:
        try:
            r = resolve_route(cfg, str(default_spec), allow_unknown=False)
            cfg["default"] = r["alias"]
        except CCError as e:
            raise CCError(f"配置中的 default={default_spec!r} 无效: {e}")
    else:
        cfg["default"] = next(iter(routes))
    return cfg


def make_adhoc_route(provider: dict, key: str, upstream: str) -> dict:
    return {
        "alias": f"{provider['id']}:{key}",
        "provider": provider,
        "key": key,
        "upstream": upstream,
        "label": key,
        "description": provider["name"],
        "suffix": "",
        "ad_hoc": True,
    }


def env_model_name(route: dict) -> str:
    """传给 Claude Code 的模型名 = 路由别名 + 可选上下文后缀（如 [1m]）。
    Claude Code 会在发给 API 前剥掉 [1m] 后缀，router 也会兼容。"""
    return route["alias"] + route.get("suffix", "")


def resolve_route(cfg: dict, spec: str, allow_unknown: bool = False) -> dict:
    spec = str(spec).strip()
    if not spec:
        raise CCError("路由不能为空")
    routes = cfg["routes"]
    providers = cfg["providers"]

    if spec in routes:
        return routes[spec]

    if ":" in spec:
        pid, rest = spec.split(":", 1)
        if pid in providers:
            alias = f"{pid}:{rest}"
            if alias in routes:
                return routes[alias]
            p = providers[pid]
            cands = [
                r for r in routes.values()
                if r["provider"]["id"] == pid
                and (r["key"] == rest or r["upstream"] == rest or r["label"] == rest)
            ]
            if len(cands) == 1:
                return cands[0]
            if allow_unknown:
                return make_adhoc_route(p, rest, rest)
            avail = ", ".join(p["models"].keys()) or "(无)"
            raise CCError(f"provider {pid!r} 中没有模型 {rest!r}。可用模型: {avail}")

    if spec in providers:
        p = providers[spec]
        if not p["models"]:
            raise CCError(f"provider {spec!r} 没有配置模型")
        first_key = next(iter(p["models"]))
        return routes[f"{spec}:{first_key}"]

    cands = [
        r for r in routes.values()
        if spec in (r["key"], r["upstream"], r["label"])
    ]
    uniq = {r["alias"]: r for r in cands}
    if len(uniq) == 1:
        return next(iter(uniq.values()))

    alias_list = ", ".join(list(routes.keys())[:8])
    if len(routes) > 8:
        alias_list += ", ..."
    raise CCError(f"未知的路由: {spec!r}。用 `cm list` 查看可用路由（例如 {alias_list}）")


def build_slots(cfg: dict, main_route: dict) -> dict:
    """返回 4 个 /model 槽位的路由配置。未显式配置的槽位自动从已有路由填充。"""
    main_alias = main_route["alias"]
    configured = cfg.get("slots_raw") or {}
    result = {slot: None for slot in SLOT_ORDER}

    for slot in SLOT_ORDER:
        val = configured.get(slot)
        if val:
            try:
                r = resolve_route(cfg, val, allow_unknown=True)
                result[slot] = {"route": r, "auto": False, "same": r["alias"] == main_alias}
            except CCError:
                result[slot] = None

    default_route = cfg["routes"][cfg["default"]]
    if result["opus"] is None:
        result["opus"] = {
            "route": default_route,
            "auto": True,
            "same": default_route["alias"] == main_alias,
        }

    used = {e["route"]["alias"] for e in result.values() if e}
    pool = [cfg["routes"][a] for a in cfg["routes"] if a != cfg["default"]]
    if not pool:
        pool = [default_route]

    idx = 0
    for slot in SLOT_ORDER:
        if result[slot] is None:
            chosen = None
            while idx < len(pool):
                cand = pool[idx]
                idx += 1
                if cand["alias"] not in used:
                    chosen = cand
                    break
            if chosen is None:
                chosen = main_route
            result[slot] = {
                "route": chosen,
                "auto": True,
                "same": chosen["alias"] == main_alias,
            }
            used.add(chosen["alias"])
    return result


def display_slot(cfg: dict, slot: str, entry: dict, main_alias: str):
    r = entry["route"]
    name = r["label"]
    desc = r["description"] or r["provider"]["name"]
    if entry.get("auto") and r["alias"] == main_alias and slot not in ("opus",):
        name = f"{name}（同当前）"
    return name, desc


def effective_port(cfg: dict) -> int:
    env_port = os.environ.get("CC_ROUTER_PORT")
    if env_port:
        try:
            return int(env_port)
        except ValueError:
            raise CCError(f"CC_ROUTER_PORT 不是有效端口: {env_port!r}")
    return int(cfg["router_port"])


def parse_upstream(base_url: str, incoming_path: str):
    """把 provider base_url 与 Claude 请求路径拼成上游 URL。
    base_url 末尾的 /v1 会被去掉，因为 Claude 请求路径本身以 /v1/messages 开头。
    """
    u = urllib.parse.urlsplit(base_url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise CCError(f"无效的 base_url: {base_url!r}")
    base_path = u.path.rstrip("/")
    if base_path.endswith("/v1"):
        base_path = base_path[:-3]
    inc = urllib.parse.urlsplit(incoming_path)
    inc_path = inc.path if inc.path.startswith("/") else "/" + (inc.path or "")
    path = (base_path + inc_path) or "/"
    port = u.port
    if port is None:
        port = 443 if u.scheme == "https" else 80
    return u.scheme, u.hostname, port, path, inc.query


def apply_auth(headers: dict, provider: dict):
    key = provider.get("api_key") or ""
    at = (provider.get("auth_type") or "bearer").lower()
    if at in ("bearer", "authorization"):
        if key:
            headers["Authorization"] = f"Bearer {key}"
    elif at in ("x-api-key", "x_api_key", "xkey"):
        if key:
            headers["x-api-key"] = key
    elif at in ("api-key", "api_key", "azure"):
        # Azure OpenAI 等使用 api-key 请求头
        if key:
            headers["api-key"] = key
    elif at == "both":
        if key:
            headers["Authorization"] = f"Bearer {key}"
            headers["x-api-key"] = key
    elif at in ("header", "custom"):
        if key:
            hname = provider.get("auth_header") or "Authorization"
            prefix = provider.get("auth_prefix") or ""
            headers[hname] = f"{prefix}{key}" if prefix else key
    elif at in ("none", ""):
        pass
    else:
        raise CCError(f"未知 auth_type: {at!r}（可用 bearer / x-api-key / api-key / both / header / none）")
    for k, v in (provider.get("headers") or {}).items():
        headers[str(k)] = str(v)


def proxy_for(scheme: str, host: str):
    """按 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY 环境变量决定是否走代理。"""
    if host in ("127.0.0.1", "localhost", "::1"):
        return None
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return None
    proxy = proxies.get(scheme) or proxies.get("all")
    if not proxy:
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:
        pass
    return proxy


def parse_proxy(proxy: str):
    if "://" not in proxy:
        proxy = "http://" + proxy
    u = urllib.parse.urlsplit(proxy)
    if not u.hostname:
        raise CCError(f"无效的代理地址: {proxy!r}")
    port = u.port or (443 if u.scheme == "https" else 80)
    auth = None
    if u.username is not None:
        cred = f"{urllib.parse.unquote(u.username)}:{urllib.parse.unquote(u.password or '')}"
        auth = "Basic " + base64.b64encode(cred.encode("utf-8")).decode("ascii")
    return u.hostname, port, auth, u.scheme


def send_upstream_request(scheme: str, host: str, port: int, path: str,
                          timeout: float, body: bytes, headers: dict):
    """建立到上游的连接并发送 POST 请求，返回已发送请求的 connection（调用方负责 getresponse/close）。"""
    proxy = proxy_for(scheme, host)
    if scheme == "https":
        ctx = ssl.create_default_context()
        if proxy:
            ph, pp, pauth, psch = parse_proxy(proxy)
            conn = http.client.HTTPSConnection(ph, port=pp, timeout=timeout, context=ctx)
            tunnel_headers = {}
            if pauth:
                tunnel_headers["Proxy-Authorization"] = pauth
            conn.set_tunnel(host, port, headers=tunnel_headers)
        else:
            conn = http.client.HTTPSConnection(host, port=port, timeout=timeout, context=ctx)
        conn.request("POST", path, body=body, headers=headers)
        return conn
    if scheme == "http":
        if proxy:
            ph, pp, pauth, psch = parse_proxy(proxy)
            if psch == "https":
                conn = http.client.HTTPSConnection(ph, port=pp, timeout=timeout, context=ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(ph, port=pp, timeout=timeout)
            host_hdr = host if port == 80 else f"{host}:{port}"
            if ":" in host and not host.startswith("["):
                host_hdr = f"[{host}]" + ("" if port == 80 else f":{port}")
            hdrs = dict(headers)
            hdrs["Host"] = host_hdr
            if pauth:
                hdrs["Proxy-Authorization"] = pauth
            conn.request("POST", f"http://{host_hdr}{path}", body=body, headers=hdrs)
        else:
            conn = http.client.HTTPConnection(host, port=port, timeout=timeout)
            conn.request("POST", path, body=body, headers=headers)
        return conn
    raise CCError(f"不支持的协议: {scheme!r}")


# ---------------------------------------------------------------------------
# Anthropic Messages <-> OpenAI Chat Completions / Responses 协议转换
# ---------------------------------------------------------------------------

def parse_provider_endpoint(provider: dict, protocol: str):
    """根据 provider.base_url 得到 OpenAI 协议真正的上游端点。"""
    base_url = str(provider.get("base_url") or "").strip()
    u = urllib.parse.urlsplit(base_url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise CCError(f"无效的 base_url: {base_url!r}")
    path = u.path.rstrip("/")
    if protocol in ("openai-chat", "openai-responses"):
        if not path:
            path = "/v1"
        if protocol == "openai-chat":
            if not path.endswith("/chat/completions"):
                path = path + "/chat/completions"
        else:
            if not path.endswith("/responses"):
                path = path + "/responses"
    port = u.port or (443 if u.scheme == "https" else 80)
    return u.scheme, u.hostname, port, path, u.query


def _blocks_to_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict):
                typ = b.get("type")
                if typ in (None, "text", "input_text", "output_text") and isinstance(b.get("text"), str):
                    parts.append(b["text"])
        return "\n".join(parts)
    return ""


def _image_block_to_openai_chat(block: dict):
    src = block.get("source")
    if not isinstance(src, dict):
        return None
    typ = src.get("type")
    if typ == "base64":
        data = src.get("data") or ""
        media = src.get("media_type") or "image/png"
        if not data:
            return None
        return {"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}}
    if typ == "url":
        url = src.get("url")
        if url:
            return {"type": "image_url", "image_url": {"url": str(url)}}
    return None


def _image_block_to_responses(block: dict):
    src = block.get("source")
    if not isinstance(src, dict):
        return None
    typ = src.get("type")
    if typ == "base64":
        data = src.get("data") or ""
        media = src.get("media_type") or "image/png"
        if not data:
            return None
        return {"type": "input_image", "image_url": f"data:{media};base64,{data}"}
    if typ == "url":
        url = src.get("url")
        if url:
            return {"type": "input_image", "image_url": str(url)}
    return None


def _tool_result_parts(block: dict):
    """返回 (文本, 图片 block 列表)"""
    tcontent = block.get("content")
    texts = []
    images = []
    if isinstance(tcontent, str):
        texts.append(tcontent)
    elif isinstance(tcontent, list):
        for sub in tcontent:
            if isinstance(sub, str):
                texts.append(sub)
            elif isinstance(sub, dict):
                st = sub.get("type")
                if st == "text" and isinstance(sub.get("text"), str):
                    texts.append(sub["text"])
                elif st == "image":
                    images.append(sub)
    elif tcontent is not None:
        try:
            texts.append(json.dumps(tcontent, ensure_ascii=False))
        except Exception:
            texts.append(str(tcontent))
    text = "\n".join(texts)
    if block.get("is_error") and not text:
        text = "Tool execution error"
    return text, images


def _tool_result_text(block: dict) -> str:
    text, _ = _tool_result_parts(block)
    return text


def _resolve_reasoning_effort(body: dict, provider: dict):
    explicit = provider.get("reasoning_effort")
    if explicit:
        v = str(explicit).strip().lower()
        if v in ("none", "off", "disabled", ""):
            return None
        return v
    if not provider.get("map_effort"):
        return None
    raw = None
    oc = body.get("output_config")
    if isinstance(oc, dict):
        raw = oc.get("effort")
    if raw is None:
        th = body.get("thinking")
        if isinstance(th, dict) and th.get("type") in ("enabled", "adaptive"):
            raw = "high"
    if raw is None:
        return None
    v = str(raw).strip().lower()
    mapping = {
        "max": "high",
        "xhigh": "high",
        "high": "high",
        "medium": "medium",
        "low": "low",
        "minimal": "minimal",
    }
    return mapping.get(v)


def _merge_extra_body(out: dict, provider: dict):
    extra = provider.get("extra_body")
    if isinstance(extra, dict):
        for k, v in extra.items():
            out[k] = v


def _map_finish_reason(finish_reason, has_tools: bool) -> str:
    fr = str(finish_reason or "").lower()
    if fr == "length":
        return "max_tokens"
    if fr in ("tool_calls", "function_call"):
        return "tool_use"
    if has_tools:
        return "tool_use"
    return "end_turn"


def _parse_tool_arguments(args):
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        s = args.strip()
        if not s:
            return {}
        try:
            val = json.loads(s)
            if isinstance(val, dict):
                return val
            return {"value": val}
        except Exception:
            return {}
    return {}


def estimate_input_tokens(body: dict) -> int:
    try:
        raw = json.dumps(
            {"system": body.get("system"), "messages": body.get("messages"), "tools": body.get("tools")},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return max(1, len(raw) // 4)
    except Exception:
        return 0


# ---- Anthropic Messages -> OpenAI Chat Completions ----

def anthropic_to_openai_chat(body: dict, provider: dict, upstream_model: str) -> dict:
    messages = []
    sys_text = _blocks_to_text(body.get("system"))
    if sys_text.strip():
        messages.append({"role": "system", "content": sys_text})

    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role == "user":
            if isinstance(content, str):
                if content:
                    messages.append({"role": "user", "content": content})
                continue
            if not isinstance(content, list):
                continue
            tool_msgs = []
            tool_images = []
            user_parts = []
            for blk in content:
                if isinstance(blk, str):
                    if blk:
                        user_parts.append({"type": "text", "text": blk})
                    continue
                if not isinstance(blk, dict):
                    continue
                typ = blk.get("type")
                if typ == "tool_result":
                    tid = str(blk.get("tool_use_id") or blk.get("id") or "")
                    text, images = _tool_result_parts(blk)
                    # OpenAI tool 消息只能放文本；图片留到后面的 user 消息
                    for imgblk in images:
                        im = _image_block_to_openai_chat(imgblk)
                        if im:
                            tool_images.append(im)
                    tool_msgs.append({"role": "tool", "tool_call_id": tid, "content": text})
                elif typ == "text":
                    t = blk.get("text")
                    if isinstance(t, str) and t:
                        user_parts.append({"type": "text", "text": t})
                elif typ == "image":
                    im = _image_block_to_openai_chat(blk)
                    if im:
                        user_parts.append(im)
                elif typ == "document":
                    src = blk.get("source")
                    if isinstance(src, dict):
                        if src.get("type") == "text" and isinstance(src.get("data"), str):
                            user_parts.append({"type": "text", "text": src["data"]})
                        elif src.get("type") == "base64" and isinstance(src.get("data"), str):
                            media = src.get("media_type") or "application/pdf"
                            user_parts.append({"type": "text", "text": f"[document: {media}]"})
            messages.extend(tool_msgs)
            if tool_images:
                messages.append({
                    "role": "user",
                    "content": [{"type": "text", "text": "Image(s) returned by tool:"}] + tool_images,
                })
            if user_parts:
                has_img = any(p.get("type") != "text" for p in user_parts)
                if has_img:
                    messages.append({"role": "user", "content": user_parts})
                else:
                    txt = "\n".join(p.get("text", "") for p in user_parts if p.get("text"))
                    if txt:
                        messages.append({"role": "user", "content": txt})
        elif role == "assistant":
            if isinstance(content, str):
                if content:
                    messages.append({"role": "assistant", "content": content})
                continue
            if not isinstance(content, list):
                continue
            texts = []
            tool_calls = []
            for blk in content:
                if isinstance(blk, str):
                    if blk:
                        texts.append(blk)
                    continue
                if not isinstance(blk, dict):
                    continue
                typ = blk.get("type")
                if typ == "text":
                    t = blk.get("text")
                    if isinstance(t, str) and t:
                        texts.append(t)
                elif typ == "tool_use":
                    tid = str(blk.get("id") or f"call_{secrets.token_hex(8)}")
                    name = str(blk.get("name") or "tool")
                    inp = blk.get("input")
                    if not isinstance(inp, dict):
                        inp = {}
                    tool_calls.append({
                        "id": tid,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(inp, ensure_ascii=False, separators=(",", ":")),
                        },
                    })
                # thinking / redacted_thinking 不回传给 OpenAI 协议
            if not texts and not tool_calls:
                continue
            out_msg = {"role": "assistant", "content": "\n\n".join(texts) if texts else ""}
            if tool_calls:
                out_msg["tool_calls"] = tool_calls
            messages.append(out_msg)
        elif role == "system":
            t = _blocks_to_text(content)
            if t.strip():
                messages.append({"role": "system", "content": t})

    out = {"model": upstream_model, "messages": messages}

    tools = body.get("tools")
    if isinstance(tools, list) and tools:
        otools = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            ttype = t.get("type")
            if ttype and ttype not in ("custom", "function", "tool"):
                continue
            name = t.get("name")
            if not name:
                continue
            schema = t.get("input_schema")
            if not isinstance(schema, dict):
                schema = t.get("parameters") if isinstance(t.get("parameters"), dict) else {"type": "object", "properties": {}}
            otools.append({
                "type": "function",
                "function": {
                    "name": str(name),
                    "description": str(t.get("description") or ""),
                    "parameters": schema,
                },
            })
        if otools:
            out["tools"] = otools

    tc = body.get("tool_choice")
    if isinstance(tc, dict):
        typ = tc.get("type")
        if typ == "auto":
            out["tool_choice"] = "auto"
        elif typ == "any":
            out["tool_choice"] = "required"
        elif typ == "none":
            out["tool_choice"] = "none"
        elif typ == "tool" and tc.get("name"):
            out["tool_choice"] = {"type": "function", "function": {"name": str(tc["name"])}}
    elif isinstance(tc, str) and tc in ("auto", "none", "required"):
        out["tool_choice"] = tc

    mt = body.get("max_tokens")
    if mt is None:
        mt = body.get("max_completion_tokens")
    field = provider.get("max_tokens_field") or "max_tokens"
    if mt is not None:
        out[field] = mt
    if body.get("temperature") is not None:
        out["temperature"] = body["temperature"]
    if body.get("top_p") is not None:
        out["top_p"] = body["top_p"]
    stops = body.get("stop_sequences")
    if stops:
        out["stop"] = stops
    stream = bool(body.get("stream"))
    out["stream"] = stream
    if stream and provider.get("stream_options", True):
        out["stream_options"] = {"include_usage": True}
    eff = _resolve_reasoning_effort(body, provider)
    if eff:
        out["reasoning_effort"] = eff
    _merge_extra_body(out, provider)
    return out


# ---- Anthropic Messages -> OpenAI Responses ----

def anthropic_to_openai_responses(body: dict, provider: dict, upstream_model: str) -> dict:
    out = {"model": upstream_model}
    sys_text = _blocks_to_text(body.get("system"))
    if sys_text.strip():
        out["instructions"] = sys_text

    input_items = []
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role == "user":
            if isinstance(content, str):
                if content:
                    input_items.append({"role": "user", "content": content})
                continue
            if not isinstance(content, list):
                continue
            pending_parts = []

            def flush_user():
                nonlocal pending_parts
                if not pending_parts:
                    return
                has_img = any(p.get("type") != "input_text" for p in pending_parts)
                if has_img:
                    input_items.append({"role": "user", "content": pending_parts})
                else:
                    txt = "\n".join(p.get("text", "") for p in pending_parts if p.get("text"))
                    if txt:
                        input_items.append({"role": "user", "content": txt})
                pending_parts = []

            for blk in content:
                if isinstance(blk, str):
                    if blk:
                        pending_parts.append({"type": "input_text", "text": blk})
                    continue
                if not isinstance(blk, dict):
                    continue
                typ = blk.get("type")
                if typ == "tool_result":
                    flush_user()
                    tid = str(blk.get("tool_use_id") or blk.get("id") or "")
                    text, images = _tool_result_parts(blk)
                    input_items.append({
                        "type": "function_call_output",
                        "call_id": tid,
                        "output": text,
                    })
                    imgs = []
                    for imgblk in images:
                        im = _image_block_to_responses(imgblk)
                        if im:
                            imgs.append(im)
                    if imgs:
                        input_items.append({
                            "role": "user",
                            "content": [{"type": "input_text", "text": "Image(s) returned by tool:"}] + imgs,
                        })
                elif typ == "text":
                    t = blk.get("text")
                    if isinstance(t, str) and t:
                        pending_parts.append({"type": "input_text", "text": t})
                elif typ == "image":
                    im = _image_block_to_responses(blk)
                    if im:
                        pending_parts.append(im)
                elif typ == "document":
                    src = blk.get("source")
                    if isinstance(src, dict) and src.get("type") == "text" and isinstance(src.get("data"), str):
                        pending_parts.append({"type": "input_text", "text": src["data"]})
            flush_user()
        elif role == "assistant":
            if isinstance(content, str):
                if content:
                    input_items.append({"role": "assistant", "content": content})
                continue
            if not isinstance(content, list):
                continue
            texts = []

            def flush_assistant():
                nonlocal texts
                if texts:
                    input_items.append({"role": "assistant", "content": "\n\n".join(texts)})
                    texts = []

            for blk in content:
                if isinstance(blk, str):
                    if blk:
                        texts.append(blk)
                    continue
                if not isinstance(blk, dict):
                    continue
                typ = blk.get("type")
                if typ == "text":
                    t = blk.get("text")
                    if isinstance(t, str) and t:
                        texts.append(t)
                elif typ == "tool_use":
                    flush_assistant()
                    tid = str(blk.get("id") or f"call_{secrets.token_hex(8)}")
                    name = str(blk.get("name") or "tool")
                    inp = blk.get("input")
                    if not isinstance(inp, dict):
                        inp = {}
                    input_items.append({
                        "type": "function_call",
                        "call_id": tid,
                        "name": name,
                        "arguments": json.dumps(inp, ensure_ascii=False, separators=(",", ":")),
                    })
            flush_assistant()
        elif role == "system":
            t = _blocks_to_text(content)
            if t.strip():
                input_items.append({"role": "system", "content": t})

    out["input"] = input_items

    tools = body.get("tools")
    if isinstance(tools, list) and tools:
        otools = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            ttype = t.get("type")
            if ttype and ttype not in ("custom", "function", "tool"):
                continue
            name = t.get("name")
            if not name:
                continue
            schema = t.get("input_schema")
            if not isinstance(schema, dict):
                schema = t.get("parameters") if isinstance(t.get("parameters"), dict) else {"type": "object", "properties": {}}
            otools.append({
                "type": "function",
                "name": str(name),
                "description": str(t.get("description") or ""),
                "parameters": schema,
            })
        if otools:
            out["tools"] = otools

    tc = body.get("tool_choice")
    if isinstance(tc, dict):
        typ = tc.get("type")
        if typ == "auto":
            out["tool_choice"] = "auto"
        elif typ == "any":
            out["tool_choice"] = "required"
        elif typ == "none":
            out["tool_choice"] = "none"
        elif typ == "tool" and tc.get("name"):
            out["tool_choice"] = {"type": "function", "name": str(tc["name"])}
    elif isinstance(tc, str) and tc in ("auto", "none", "required"):
        out["tool_choice"] = tc

    mt = body.get("max_tokens")
    if mt is None:
        mt = body.get("max_completion_tokens")
    if mt is not None:
        out["max_output_tokens"] = mt
    if body.get("temperature") is not None:
        out["temperature"] = body["temperature"]
    if body.get("top_p") is not None:
        out["top_p"] = body["top_p"]
    out["stream"] = bool(body.get("stream"))
    out["store"] = bool(provider.get("store", False))
    eff = _resolve_reasoning_effort(body, provider)
    if eff:
        out["reasoning"] = {"effort": eff}
    _merge_extra_body(out, provider)
    return out


# ---- OpenAI Chat Completions -> Anthropic Messages ----

def openai_chat_response_to_anthropic(resp: dict, requested_model: str, provider: dict) -> dict:
    emit_thinking = provider.get("emit_thinking", True) is not False
    choices = resp.get("choices") if isinstance(resp.get("choices"), list) else []
    first = choices[0] if choices and isinstance(choices[0], dict) else {}
    msg = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = []

    reasoning = msg.get("reasoning_content")
    if not isinstance(reasoning, str) or not reasoning:
        reasoning = msg.get("reasoning")
    if emit_thinking and isinstance(reasoning, str) and reasoning:
        content.append({"type": "thinking", "thinking": reasoning, "signature": ""})

    text = msg.get("content")
    if isinstance(text, list):
        text = "\n".join(
            p.get("text", "") for p in text
            if isinstance(p, dict) and isinstance(p.get("text"), str)
        )
    if isinstance(text, str) and text:
        content.append({"type": "text", "text": text})

    has_tools = False
    for tc in msg.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = str(fn.get("name") or "tool")
        tid = str(tc.get("id") or f"toolu_{secrets.token_hex(8)}")
        inp = _parse_tool_arguments(fn.get("arguments"))
        content.append({"type": "tool_use", "id": tid, "name": name, "input": inp})
        has_tools = True

    if not content:
        content = [{"type": "text", "text": ""}]

    stop_reason = _map_finish_reason(first.get("finish_reason"), has_tools)
    usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
    in_tok = usage.get("prompt_tokens")
    out_tok = usage.get("completion_tokens")
    if in_tok is None:
        in_tok = usage.get("input_tokens", 0)
    if out_tok is None:
        out_tok = usage.get("output_tokens", 0)
    usage_out = {"input_tokens": int(in_tok or 0), "output_tokens": int(out_tok or 0)}
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens"):
        usage_out["cache_read_input_tokens"] = int(details["cached_tokens"])

    return {
        "id": resp.get("id") or f"msg_{secrets.token_hex(12)}",
        "type": "message",
        "role": "assistant",
        "model": resp.get("model") or requested_model or "",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage_out,
    }


# ---- OpenAI Responses -> Anthropic Messages ----

def openai_responses_response_to_anthropic(resp: dict, requested_model: str, provider: dict) -> dict:
    emit_thinking = provider.get("emit_thinking", True) is not False
    content = []
    has_tools = False
    output = resp.get("output") if isinstance(resp.get("output"), list) else []
    for item in output:
        if not isinstance(item, dict):
            continue
        typ = item.get("type")
        if typ == "reasoning":
            if emit_thinking:
                texts = []
                for key in ("summary", "content"):
                    for sub in item.get(key) or []:
                        if isinstance(sub, dict) and isinstance(sub.get("text"), str) and sub["text"]:
                            texts.append(sub["text"])
                if texts:
                    content.append({"type": "thinking", "thinking": "\n".join(texts), "signature": ""})
        elif typ == "message":
            for sub in item.get("content") or []:
                if isinstance(sub, dict) and isinstance(sub.get("text"), str) and sub["text"]:
                    content.append({"type": "text", "text": sub["text"]})
        elif typ == "function_call":
            name = str(item.get("name") or "tool")
            tid = str(item.get("call_id") or item.get("id") or f"toolu_{secrets.token_hex(8)}")
            inp = _parse_tool_arguments(item.get("arguments"))
            content.append({"type": "tool_use", "id": tid, "name": name, "input": inp})
            has_tools = True

    if not content:
        ot = resp.get("output_text")
        if isinstance(ot, str) and ot:
            content.append({"type": "text", "text": ot})
        else:
            content = [{"type": "text", "text": ""}]

    status = resp.get("status")
    inc = resp.get("incomplete_details") if isinstance(resp.get("incomplete_details"), dict) else {}
    if status == "incomplete" and inc.get("reason") in ("max_output_tokens", "max_tokens"):
        stop_reason = "max_tokens"
    elif has_tools:
        stop_reason = "tool_use"
    else:
        stop_reason = "end_turn"

    usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
    usage_out = {
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
    }
    details = usage.get("input_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens"):
        usage_out["cache_read_input_tokens"] = int(details["cached_tokens"])

    return {
        "id": resp.get("id") or f"msg_{secrets.token_hex(12)}",
        "type": "message",
        "role": "assistant",
        "model": resp.get("model") or requested_model or "",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage_out,
    }


# ---- SSE / Anthropic 流式事件 ----

def iter_sse_lines(resp):
    buf = b""
    while True:
        try:
            chunk = resp.read1(65536)
        except AttributeError:
            chunk = resp.read(65536)
        if not chunk:
            break
        buf += chunk
        while True:
            idx = buf.find(b"\n")
            if idx < 0:
                break
            line = buf[:idx]
            buf = buf[idx + 1:]
            if line.endswith(b"\r"):
                line = line[:-1]
            yield line
    if buf:
        line = buf
        if line.endswith(b"\r"):
            line = line[:-1]
        yield line


def iter_sse_events(resp):
    event = None
    data_lines = []
    for raw in iter_sse_lines(resp):
        line = raw.decode("utf-8", "replace")
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if not sep:
            continue
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value.strip()
        elif field == "data":
            data_lines.append(value)
    if data_lines:
        yield event, "\n".join(data_lines)


class SSEWriter:
    def __init__(self, handler):
        self.h = handler
        self.bytes = 0
        self.started = False

    def start(self, content_type: str = "text/event-stream; charset=utf-8"):
        if self.started:
            return
        self.h.send_response(200)
        self.h.send_header("Content-Type", content_type)
        self.h.send_header("Cache-Control", "no-cache")
        self.h.send_header("Transfer-Encoding", "chunked")
        self.h.end_headers()
        self.h._headers_sent = True
        self.started = True

    def event(self, name: str, obj: dict):
        payload = (
            f"event: {name}\n"
            f"data: {json.dumps(obj, ensure_ascii=False, separators=(',', ':'))}\n\n"
        ).encode("utf-8")
        self.h.wfile.write(f"{len(payload):X}\r\n".encode("ascii") + payload + b"\r\n")
        self.h.wfile.flush()
        self.bytes += len(payload)

    def close(self):
        if not self.started:
            return
        try:
            self.h.wfile.write(b"0\r\n\r\n")
            self.h.wfile.flush()
        except Exception:
            pass
        self.started = False


class AnthropicStreamBuilder:
    def __init__(self, writer: SSEWriter, model: str, input_tokens: int):
        self.w = writer
        self.model = model or ""
        self.input_tokens = int(input_tokens or 0)
        self.msg_id = f"msg_{secrets.token_hex(12)}"
        self.started = False
        self.finished = False
        self.next_index = 0
        self.current = None
        self.current_kind = None

    def ensure_started(self, msg_id=None, model=None):
        if self.started:
            return
        if msg_id:
            self.msg_id = str(msg_id)
        if model:
            self.model = str(model)
        self.w.event("message_start", {
            "type": "message_start",
            "message": {
                "id": self.msg_id,
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": self.model,
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": self.input_tokens, "output_tokens": 0},
            },
        })
        self.started = True

    def _close_current(self):
        if self.current is not None:
            self.w.event("content_block_stop", {"type": "content_block_stop", "index": self.current})
            self.current = None
            self.current_kind = None

    def _start_block(self, kind: str):
        self.ensure_started()
        if self.current_kind == kind and self.current is not None:
            return self.current
        self._close_current()
        idx = self.next_index
        self.next_index += 1
        if kind == "text":
            block = {"type": "text", "text": ""}
        elif kind == "thinking":
            block = {"type": "thinking", "thinking": "", "signature": ""}
        else:
            block = {"type": "text", "text": ""}
        self.w.event("content_block_start", {
            "type": "content_block_start",
            "index": idx,
            "content_block": block,
        })
        self.current = idx
        self.current_kind = kind
        return idx

    def text_delta(self, text: str):
        if not text:
            return
        idx = self._start_block("text")
        self.w.event("content_block_delta", {
            "type": "content_block_delta",
            "index": idx,
            "delta": {"type": "text_delta", "text": text},
        })

    def thinking_delta(self, text: str):
        if not text:
            return
        idx = self._start_block("thinking")
        self.w.event("content_block_delta", {
            "type": "content_block_delta",
            "index": idx,
            "delta": {"type": "thinking_delta", "thinking": text},
        })

    def emit_tool_use(self, tid: str, name: str, args_str: str):
        self.ensure_started()
        self._close_current()
        idx = self.next_index
        self.next_index += 1
        if not tid:
            tid = f"toolu_{secrets.token_hex(8)}"
        if not name:
            name = "tool"
        self.w.event("content_block_start", {
            "type": "content_block_start",
            "index": idx,
            "content_block": {
                "type": "tool_use",
                "id": str(tid),
                "name": str(name),
                "input": {},
            },
        })
        if args_str is None:
            args_str = ""
        if not isinstance(args_str, str):
            args_str = json.dumps(args_str, ensure_ascii=False, separators=(",", ":"))
        if not args_str.strip():
            args_str = "{}"
        self.w.event("content_block_delta", {
            "type": "content_block_delta",
            "index": idx,
            "delta": {"type": "input_json_delta", "partial_json": args_str},
        })
        self.w.event("content_block_stop", {"type": "content_block_stop", "index": idx})

    def finish(self, stop_reason: str = "end_turn", output_tokens: int = 0, input_tokens=None):
        if self.finished:
            return
        self.ensure_started()
        self._close_current()
        usage = {"output_tokens": int(output_tokens or 0)}
        if input_tokens is not None:
            usage["input_tokens"] = int(input_tokens or 0)
        self.w.event("message_delta", {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason or "end_turn", "stop_sequence": None},
            "usage": usage,
        })
        self.w.event("message_stop", {"type": "message_stop"})
        self.finished = True

    def error_event(self, message: str):
        self.ensure_started()
        self.w.event("error", {
            "type": "error",
            "error": {"type": "api_error", "message": str(message)},
        })


def write_anthropic_message_sse(writer: SSEWriter, msg: dict):
    """把一个完整的 Anthropic Message 对象写成 SSE 事件序列。"""
    writer.start()
    message = dict(msg)
    content = message.get("content") or []
    usage = message.get("usage") or {}
    start_msg = dict(message)
    start_msg["content"] = []
    start_msg["stop_reason"] = None
    start_msg["stop_sequence"] = None
    start_msg["usage"] = {"input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": 0}
    writer.event("message_start", {"type": "message_start", "message": start_msg})
    for idx, blk in enumerate(content):
        if not isinstance(blk, dict):
            continue
        typ = blk.get("type")
        if typ == "text":
            writer.event("content_block_start", {
                "type": "content_block_start", "index": idx,
                "content_block": {"type": "text", "text": ""},
            })
            if blk.get("text"):
                writer.event("content_block_delta", {
                    "type": "content_block_delta", "index": idx,
                    "delta": {"type": "text_delta", "text": blk["text"]},
                })
            writer.event("content_block_stop", {"type": "content_block_stop", "index": idx})
        elif typ == "thinking":
            writer.event("content_block_start", {
                "type": "content_block_start", "index": idx,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            })
            if blk.get("thinking"):
                writer.event("content_block_delta", {
                    "type": "content_block_delta", "index": idx,
                    "delta": {"type": "thinking_delta", "thinking": blk["thinking"]},
                })
            writer.event("content_block_stop", {"type": "content_block_stop", "index": idx})
        elif typ == "tool_use":
            writer.event("content_block_start", {
                "type": "content_block_start", "index": idx,
                "content_block": {
                    "type": "tool_use",
                    "id": blk.get("id") or f"toolu_{secrets.token_hex(8)}",
                    "name": blk.get("name") or "tool",
                    "input": {},
                },
            })
            writer.event("content_block_delta", {
                "type": "content_block_delta", "index": idx,
                "delta": {
                    "type": "input_json_delta",
                    "partial_json": json.dumps(blk.get("input") or {}, ensure_ascii=False, separators=(",", ":")),
                },
            })
            writer.event("content_block_stop", {"type": "content_block_stop", "index": idx})
    delta_usage = {"output_tokens": int(usage.get("output_tokens") or 0)}
    if "input_tokens" in usage:
        delta_usage["input_tokens"] = int(usage.get("input_tokens") or 0)
    writer.event("message_delta", {
        "type": "message_delta",
        "delta": {"stop_reason": message.get("stop_reason") or "end_turn", "stop_sequence": None},
        "usage": delta_usage,
    })
    writer.event("message_stop", {"type": "message_stop"})
    writer.close()


def translate_openai_chat_stream(handler, resp, requested_model: str, input_tokens: int, provider: dict):
    writer = SSEWriter(handler)
    writer.start()
    builder = AnthropicStreamBuilder(writer, requested_model, input_tokens)
    emit_thinking = provider.get("emit_thinking", True) is not False
    finish_reason = None
    usage = None
    tools = {}
    out_chars = 0
    try:
        for _, data_str in iter_sse_events(resp):
            if not data_str:
                continue
            if data_str.strip() == "[DONE]":
                break
            try:
                obj = json.loads(data_str)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("error") and not obj.get("choices"):
                err = obj.get("error")
                msg = err.get("message") if isinstance(err, dict) else str(err)
                builder.error_event(str(msg or "upstream error"))
                writer.close()
                return {"bytes": writer.bytes, "stop_reason": None, "output_tokens": 0, "error": msg}
            if obj.get("id") or obj.get("model"):
                builder.ensure_started(msg_id=obj.get("id"), model=obj.get("model") or requested_model)
            if isinstance(obj.get("usage"), dict):
                usage = obj["usage"]
            choices = obj.get("choices") if isinstance(obj.get("choices"), list) else []
            for ch in choices:
                if not isinstance(ch, dict):
                    continue
                delta = ch.get("delta") if isinstance(ch.get("delta"), dict) else {}
                rtext = None
                for rk in ("reasoning_content", "reasoning", "thinking"):
                    v = delta.get(rk)
                    if isinstance(v, str) and v:
                        rtext = v
                        break
                if rtext and emit_thinking:
                    builder.thinking_delta(rtext)
                    out_chars += len(rtext)
                c = delta.get("content")
                if isinstance(c, str) and c:
                    builder.text_delta(c)
                    out_chars += len(c)
                elif isinstance(c, list):
                    for part in c:
                        if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]:
                            builder.text_delta(part["text"])
                            out_chars += len(part["text"])
                for tc in delta.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    try:
                        idx = int(tc.get("index", 0))
                    except Exception:
                        idx = 0
                    entry = tools.setdefault(idx, {"id": "", "name": "", "args": []})
                    if tc.get("id"):
                        entry["id"] = str(tc["id"])
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    if fn.get("name") and not entry["name"]:
                        entry["name"] = str(fn["name"])
                    if fn.get("arguments") is not None:
                        a = fn.get("arguments")
                        if isinstance(a, str):
                            entry["args"].append(a)
                            out_chars += len(a)
                        elif isinstance(a, dict):
                            s_a = json.dumps(a, ensure_ascii=False, separators=(",", ":"))
                            entry["args"].append(s_a)
                            out_chars += len(s_a)
                if ch.get("finish_reason"):
                    finish_reason = ch["finish_reason"]

        has_tools = False
        for idx in sorted(tools.keys()):
            e = tools[idx]
            if not e.get("name") and not e.get("args"):
                continue
            builder.emit_tool_use(
                e.get("id") or f"toolu_{secrets.token_hex(8)}",
                e.get("name") or "tool",
                "".join(e["args"]),
            )
            has_tools = True
        stop = _map_finish_reason(finish_reason, has_tools)
        out_tok = 0
        in_tok = None
        if isinstance(usage, dict):
            out_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
            if usage.get("prompt_tokens") is not None:
                in_tok = int(usage.get("prompt_tokens") or 0)
            elif usage.get("input_tokens") is not None:
                in_tok = int(usage.get("input_tokens") or 0)
        if not out_tok:
            out_tok = max(0, out_chars // 4)
        builder.finish(stop, out_tok, in_tok)
        writer.close()
        return {"bytes": writer.bytes, "stop_reason": stop, "output_tokens": out_tok}
    except (BrokenPipeError, ConnectionResetError):
        try:
            writer.close()
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            builder.error_event(f"cc-router translate error: {e}")
            writer.close()
        except Exception:
            pass
        raise


def translate_openai_responses_stream(handler, resp, requested_model: str, input_tokens: int, provider: dict):
    writer = SSEWriter(handler)
    writer.start()
    builder = AnthropicStreamBuilder(writer, requested_model, input_tokens)
    emit_thinking = provider.get("emit_thinking", True) is not False
    response_id = None
    final_response = None
    usage = None
    finish_reason = None
    got_text_delta = False
    out_chars = 0
    tools = {}

    def find_tool_key(obj, create=False):
        for cand in (obj.get("item_id"), obj.get("call_id")):
            if cand is not None and str(cand) in tools:
                return str(cand)
        oi = obj.get("output_index")
        if oi is not None:
            for k, e in tools.items():
                if e.get("output_index") is not None and str(e.get("output_index")) == str(oi):
                    return k
            if create:
                key = str(oi)
                tools[key] = {"output_index": oi, "id": "", "name": "", "args": []}
                return key
        if create:
            key = f"idx{len(tools)}"
            tools[key] = {"output_index": None, "id": "", "name": "", "args": []}
            return key
        return None

    try:
        for ev_name, data_str in iter_sse_events(resp):
            if not data_str:
                continue
            if data_str.strip() == "[DONE]":
                break
            try:
                obj = json.loads(data_str)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            etype = ev_name or obj.get("type") or ""
            if etype == "response.created":
                r = obj.get("response") if isinstance(obj.get("response"), dict) else {}
                response_id = r.get("id") or response_id
                builder.ensure_started(msg_id=response_id, model=r.get("model") or requested_model)
            elif etype == "response.output_text.delta":
                delta = obj.get("delta")
                if isinstance(delta, str) and delta:
                    builder.text_delta(delta)
                    got_text_delta = True
                    out_chars += len(delta)
            elif etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta", "response.reasoning.delta"):
                delta = obj.get("delta")
                if emit_thinking and isinstance(delta, str) and delta:
                    builder.thinking_delta(delta)
                    out_chars += len(delta)
            elif etype == "response.output_item.added":
                item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
                if item.get("type") == "function_call":
                    key = str(item.get("id") or obj.get("output_index") or f"idx{len(tools)}")
                    args0 = item.get("arguments")
                    tools[key] = {
                        "output_index": obj.get("output_index"),
                        "id": str(item.get("call_id") or item.get("id") or ""),
                        "name": str(item.get("name") or ""),
                        "args": [args0] if isinstance(args0, str) and args0 else [],
                    }
            elif etype == "response.function_call_arguments.delta":
                delta = obj.get("delta")
                key = find_tool_key(obj, create=True)
                if key is not None and isinstance(delta, str):
                    tools[key]["args"].append(delta)
                    out_chars += len(delta)
                if key is not None and obj.get("name") and not tools[key]["name"]:
                    tools[key]["name"] = str(obj["name"])
            elif etype == "response.function_call_arguments.done":
                args_final = obj.get("arguments")
                key = find_tool_key(obj, create=True)
                if key is not None and isinstance(args_final, str):
                    tools[key]["args"] = [args_final]
            elif etype == "response.output_item.done":
                item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
                if item.get("type") == "function_call":
                    key = find_tool_key(obj, create=False)
                    if key is None:
                        key = str(item.get("id") or obj.get("output_index") or f"idx{len(tools)}")
                        tools[key] = {"output_index": obj.get("output_index"), "id": "", "name": "", "args": []}
                    if item.get("call_id") or item.get("id"):
                        tools[key]["id"] = str(item.get("call_id") or item.get("id"))
                    if item.get("name"):
                        tools[key]["name"] = str(item["name"])
                    if isinstance(item.get("arguments"), str):
                        tools[key]["args"] = [item["arguments"]]
            elif etype in ("response.completed", "response.incomplete", "response.done"):
                final_response = obj.get("response") if isinstance(obj.get("response"), dict) else obj
                r = final_response
                response_id = r.get("id") or response_id
                if isinstance(r.get("usage"), dict):
                    usage = r["usage"]
                status = r.get("status")
                inc = r.get("incomplete_details") if isinstance(r.get("incomplete_details"), dict) else {}
                if status == "incomplete" and inc.get("reason") in ("max_output_tokens", "max_tokens"):
                    finish_reason = "length"
            elif etype in ("response.failed", "error"):
                r = obj.get("response") if isinstance(obj.get("response"), dict) else {}
                err = r.get("error") or obj.get("error") or {}
                msg = err.get("message") if isinstance(err, dict) else str(err)
                builder.ensure_started(msg_id=response_id, model=requested_model)
                builder.error_event(str(msg or "upstream error"))
                writer.close()
                return {"bytes": writer.bytes, "stop_reason": None, "output_tokens": 0, "error": msg}

        final_resp = final_response if isinstance(final_response, dict) else {}
        output_items = final_resp.get("output") if isinstance(final_resp.get("output"), list) else []

        tool_calls = []
        for item in output_items:
            if isinstance(item, dict) and item.get("type") == "function_call":
                tool_calls.append({
                    "id": str(item.get("call_id") or item.get("id") or f"toolu_{secrets.token_hex(8)}"),
                    "name": str(item.get("name") or "tool"),
                    "args": item.get("arguments") if isinstance(item.get("arguments"), str) else "",
                })
        if not tool_calls:
            for k in tools:
                e = tools[k]
                if not e.get("name") and not e.get("args"):
                    continue
                tool_calls.append({
                    "id": e.get("id") or f"toolu_{secrets.token_hex(8)}",
                    "name": e.get("name") or "tool",
                    "args": "".join(e["args"]),
                })

        # 有些实现只在 response.completed 里给出完整文本
        if not got_text_delta and output_items:
            for item in output_items:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "message":
                    for sub in item.get("content") or []:
                        if isinstance(sub, dict) and isinstance(sub.get("text"), str) and sub["text"]:
                            builder.text_delta(sub["text"])
                            got_text_delta = True
                            out_chars += len(sub["text"])
                elif item.get("type") == "reasoning" and emit_thinking:
                    texts = []
                    for key in ("summary", "content"):
                        for sub in item.get(key) or []:
                            if isinstance(sub, dict) and isinstance(sub.get("text"), str) and sub["text"]:
                                texts.append(sub["text"])
                    if texts:
                        builder.thinking_delta("\n".join(texts))
                        out_chars += sum(len(t) for t in texts)
        elif not output_items and not got_text_delta and isinstance(final_resp.get("output_text"), str):
            builder.text_delta(final_resp["output_text"])
            out_chars += len(final_resp["output_text"])

        for tc in tool_calls:
            builder.emit_tool_use(tc["id"], tc["name"], tc["args"])
        has_tools = bool(tool_calls)
        if finish_reason == "length":
            stop = "max_tokens"
        elif has_tools:
            stop = "tool_use"
        else:
            stop = "end_turn"
        usage_obj = usage if isinstance(usage, dict) else (final_resp.get("usage") if isinstance(final_resp.get("usage"), dict) else {})
        in_tok = usage_obj.get("input_tokens")
        out_tok = usage_obj.get("output_tokens")
        out_tok_i = int(out_tok or 0)
        if not out_tok_i:
            out_tok_i = max(0, out_chars // 4)
        in_tok_i = int(in_tok) if in_tok is not None else None
        builder.finish(stop, out_tok_i, in_tok_i)
        writer.close()
        return {"bytes": writer.bytes, "stop_reason": stop, "output_tokens": out_tok_i}
    except (BrokenPipeError, ConnectionResetError):
        try:
            writer.close()
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            builder.error_event(f"cc-router translate error: {e}")
            writer.close()
        except Exception:
            pass
        raise


def _openai_error_message(body_bytes: bytes) -> str:
    try:
        obj = json.loads(body_bytes.decode("utf-8", "replace"))
        if isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or err.get("type")
                if msg:
                    return str(msg)
                return json.dumps(err, ensure_ascii=False)[:500]
            if obj.get("message"):
                return str(obj["message"])
            return json.dumps(obj, ensure_ascii=False)[:500]
    except Exception:
        pass
    return body_bytes.decode("utf-8", "replace")[:500]


# ---------------------------------------------------------------------------
# 本地路由进程
# ---------------------------------------------------------------------------

class RouterState:
    def __init__(self, config_file: str, token_file: str, log_file: str):
        self.config_file = config_file
        self.token_file = token_file
        self.log_file = log_file
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._cfg = None
        self._sig = None

    def log(self, msg: str):
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg.rstrip() + "\n"
        try:
            with self._log_lock:
                with open(self.log_file, "a", encoding="utf-8") as f:
                    f.write(line)
        except Exception:
            pass

    def token(self) -> str:
        try:
            with open(self.token_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def get_cfg(self) -> dict:
        try:
            st = os.stat(self.config_file)
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if self._cfg is not None and sig == self._sig:
            return self._cfg
        with self._lock:
            if self._cfg is not None and sig == self._sig:
                return self._cfg
            try:
                cfg = load_config(self.config_file)
                self._cfg = cfg
                self._sig = sig
                self.log(f"配置已加载: {self.config_file} ({len(cfg['routes'])} 个模型路由)")
                return cfg
            except Exception as e:
                if self._cfg is not None:
                    self.log(f"配置重载失败，继续使用旧配置: {e}")
                    return self._cfg
                raise


def resolve_request_route(cfg: dict, requested):
    req = str(requested or "").strip() or cfg["default"]
    routes = cfg["routes"]
    if req in routes:
        return routes[req]

    # 精确匹配模型 key / upstream 名
    matches = [r for r in routes.values() if r["upstream"] == req or r["key"] == req]
    uniq = {r["alias"]: r for r in matches}
    if len(uniq) == 1:
        return next(iter(uniq.values()))

    # 精确匹配显示名
    matches = [r for r in routes.values() if r["label"] == req]
    uniq = {r["alias"]: r for r in matches}
    if len(uniq) == 1:
        return next(iter(uniq.values()))

    # Claude Code 有时会给模型名加 [1m] 之类的上下文后缀
    m = re.search(r"\[[0-9]+(?:\.[0-9]+)?m\]$", req)
    if m:
        base = req[:m.start()]
        if base in routes:
            return routes[base]
        matches = [r for r in routes.values() if r["upstream"] == req or r["key"] == base or r["upstream"] == base]
        uniq = {r["alias"]: r for r in matches}
        if len(uniq) == 1:
            return next(iter(uniq.values()))

    # provider:任意模型名（临时使用未登记的模型）
    if ":" in req:
        pid, rest = req.split(":", 1)
        if pid in cfg["providers"]:
            return make_adhoc_route(cfg["providers"][pid], rest, rest)

    # 兜底：转发到默认 provider，保留原模型名
    default_route = routes[cfg["default"]]
    provider = default_route["provider"]
    r = dict(default_route)
    r.update({
        "alias": req,
        "key": req,
        "upstream": req,
        "label": req,
        "ad_hoc": True,
        "fallback": True,
    })
    return r


def _anthropic_error_type(status: int) -> str:
    mapping = {
        400: "invalid_request_error",
        401: "authentication_error",
        403: "permission_error",
        404: "not_found_error",
        413: "request_too_large",
        429: "rate_limit_error",
        529: "overloaded_error",
    }
    return mapping.get(int(status), "api_error")


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "cc-router/" + VERSION

    def log_message(self, fmt, *args):  # 静默，统一写自己的日志
        pass

    # ---- 响应辅助 ----
    def _send_json(self, status: int, obj: dict):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()

    def _error(self, status: int, err_type: str, message: str):
        self._send_json(status, {
            "type": "error",
            "error": {"type": err_type, "message": message},
        })

    def _read_body(self) -> bytes:
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = self.rfile.readline(65536)
                if not line:
                    break
                size = int(line.split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while True:
                        l = self.rfile.readline(65536)
                        if not l or l in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(chunks)
        cl = self.headers.get("Content-Length")
        if not cl:
            return b""
        return self.rfile.read(int(cl))

    def _authorized(self) -> bool:
        tok = self.server.state.token()
        if not tok:
            return False
        auth = self.headers.get("Authorization") or ""
        xkey = self.headers.get("x-api-key") or ""
        return auth == f"Bearer {tok}" or xkey == tok

    # ---- GET ----
    def do_GET(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                cfg_error = None
                info = {
                    "service": "cc-router",
                    "version": VERSION,
                    "pid": os.getpid(),
                    "config": self.server.state.config_file,
                }
                try:
                    cfg = self.server.state.get_cfg()
                    info["routes"] = len(cfg["routes"])
                    info["providers"] = list(cfg["providers"].keys())
                except Exception as e:
                    cfg_error = str(e)
                if cfg_error:
                    info["error"] = cfg_error
                self._send_json(200, info)
            else:
                self._error(404, "not_found_error", "cc-router: not found")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    # ---- POST ----
    def do_POST(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/shutdown":
                if not self._authorized():
                    self._error(401, "authentication_error", "cc-router: invalid local token")
                    return
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if not self._authorized():
                self._error(401, "authentication_error", "cc-router: invalid local token")
                return

            self._proxy(path)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            self.server.state.log("HANDLER ERROR\n" + traceback.format_exc())
            if not getattr(self, "_headers_sent", False):
                try:
                    self._error(500, "api_error", "cc-router: internal error")
                except Exception:
                    pass
            self.close_connection = True

    def _proxy(self, path: str):
        state: RouterState = self.server.state
        raw_body = self._read_body()
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._error(400, "invalid_request_error", "cc-router: request body is not valid JSON")
            return
        if not isinstance(data, dict):
            self._error(400, "invalid_request_error", "cc-router: request body must be a JSON object")
            return

        try:
            cfg = state.get_cfg()
        except Exception as e:
            self._error(500, "api_error", f"cc-router: config error: {e}")
            return

        requested = data.get("model")
        route = resolve_request_route(cfg, requested)
        provider = route["provider"]
        protocol = provider.get("protocol", "anthropic")

        if protocol != "anthropic":
            if path.endswith("/count_tokens"):
                est = estimate_input_tokens(data)
                self._send_json(200, {"input_tokens": est})
                state.log(
                    f"RES 200 route={route['alias']} model={requested!r} count_tokens~{est}"
                )
                return
            if path == "/v1/messages" or path.endswith("/messages"):
                self._proxy_translated(route, provider, protocol, data, requested, path)
                return
            self._error(404, "not_found_error", "cc-router: not found")
            return

        data["model"] = route["upstream"]
        new_body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        try:
            scheme, host, port, up_path, query = parse_upstream(provider["base_url"], self.path)
        except Exception as e:
            self._error(500, "api_error", f"cc-router: {e}")
            return
        if query:
            up_path = f"{up_path}?{query}"

        # 过滤 hop-by-hop 头并替换认证
        skip = {
            "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
            "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
            "accept-encoding", "authorization", "x-api-key",
        }
        up_headers = {}
        lower_keys = set()
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in skip:
                continue
            up_headers[k] = v
            lower_keys.add(lk)
        up_headers["Content-Length"] = str(len(new_body))
        up_headers["Accept-Encoding"] = "identity"
        if "anthropic-version" not in lower_keys:
            up_headers["anthropic-version"] = "2023-06-01"
        try:
            apply_auth(up_headers, provider)
        except Exception as e:
            self._error(500, "api_error", f"cc-router: {e}")
            return

        start = time.time()
        flag = " (fallback)" if route.get("fallback") else (" (adhoc)" if route.get("ad_hoc") else "")
        state.log(
            f"REQ {self.command} {path} model={requested!r} route={route['alias']}{flag} "
            f"proto=anthropic -> {provider['id']}/{route['upstream']} auth={provider['auth_type']}"
        )

        conn = None
        try:
            conn = send_upstream_request(
                scheme, host, port, up_path, provider["timeout"], new_body, up_headers
            )
            resp = conn.getresponse()
            status = resp.status
            reason = resp.reason

            resp_headers = resp.getheaders()
            lower_resp = {k.lower(): v for k, v in resp_headers}
            upstream_chunked = "chunked" in (lower_resp.get("transfer-encoding") or "").lower()
            clen = lower_resp.get("content-length")
            use_chunked = upstream_chunked or clen is None

            self.send_response(status, reason)
            resp_skip = {
                "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
                "te", "trailer", "transfer-encoding", "upgrade", "content-length",
            }
            for k, v in resp_headers:
                if k.lower() in resp_skip:
                    continue
                self.send_header(k, v)
            if use_chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(clen))
            self.end_headers()
            self._headers_sent = True

            total = 0
            while True:
                try:
                    chunk = resp.read1(65536)
                except AttributeError:
                    chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if use_chunked:
                    self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii"))
                    self.wfile.write(chunk)
                    self.wfile.write(b"\r\n")
                else:
                    self.wfile.write(chunk)
                self.wfile.flush()
            if use_chunked:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

            state.log(
                f"RES {status} route={route['alias']} model={requested!r} "
                f"bytes={total} {time.time() - start:.2f}s"
            )
        except socket.timeout:
            state.log(f"TIMEOUT route={route['alias']} {time.time() - start:.2f}s")
            if not getattr(self, "_headers_sent", False):
                try:
                    self._error(504, "api_error", "cc-router: upstream timeout")
                except Exception:
                    pass
            self.close_connection = True
        except Exception as e:
            state.log(
                f"ERROR route={route['alias']} model={requested!r} {time.time() - start:.2f}s: {e!r}\n"
                + traceback.format_exc()
            )
            if not getattr(self, "_headers_sent", False):
                try:
                    self._error(502, "api_error", f"cc-router: upstream error: {e}")
                except Exception:
                    pass
            self.close_connection = True
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


    def _proxy_translated(self, route: dict, provider: dict, protocol: str, data: dict,
                          requested, path: str):
        state: RouterState = self.server.state
        start = time.time()
        flag = " (fallback)" if route.get("fallback") else (" (adhoc)" if route.get("ad_hoc") else "")
        state.log(
            f"REQ {self.command} {path} model={requested!r} route={route['alias']}{flag} "
            f"proto={protocol} -> {provider['id']}/{route['upstream']} auth={provider['auth_type']}"
        )
        model_for_response = requested or route["alias"]
        stream_requested = bool(data.get("stream"))
        try:
            if protocol == "openai-chat":
                up_obj = anthropic_to_openai_chat(data, provider, route["upstream"])
            elif protocol == "openai-responses":
                up_obj = anthropic_to_openai_responses(data, provider, route["upstream"])
            else:
                raise CCError(f"不支持的 protocol: {protocol!r}")
        except Exception as e:
            state.log(f"TRANSLATE ERROR route={route['alias']} proto={protocol}: {e!r}")
            self._error(400, "invalid_request_error", f"cc-router: request translation failed: {e}")
            return

        up_body = json.dumps(up_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            scheme, host, port, up_path, query = parse_provider_endpoint(provider, protocol)
        except Exception as e:
            self._error(500, "api_error", f"cc-router: {e}")
            return
        if query:
            up_path = f"{up_path}?{query}"

        up_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream_requested else "application/json",
            "Accept-Encoding": "identity",
        }
        try:
            apply_auth(up_headers, provider)
        except Exception as e:
            self._error(500, "api_error", f"cc-router: {e}")
            return

        input_tokens = estimate_input_tokens(data)
        conn = None
        try:
            conn = send_upstream_request(
                scheme, host, port, up_path, provider["timeout"], up_body, up_headers
            )
            resp = conn.getresponse()
            status = resp.status

            if status >= 400:
                err_raw = resp.read()
                msg = _openai_error_message(err_raw)
                state.log(
                    f"RES {status} route={route['alias']} proto={protocol} "
                    f"error={msg[:300]!r} {time.time() - start:.2f}s"
                )
                self._error(status, _anthropic_error_type(status), f"upstream {provider['id']}: {msg}")
                return

            ctype = (resp.getheader("Content-Type") or "").lower()
            if stream_requested:
                if "text/event-stream" in ctype:
                    if protocol == "openai-chat":
                        info = translate_openai_chat_stream(
                            self, resp, model_for_response, input_tokens, provider
                        )
                    else:
                        info = translate_openai_responses_stream(
                            self, resp, model_for_response, input_tokens, provider
                        )
                    state.log(
                        f"RES {status} route={route['alias']} proto={protocol} "
                        f"stream bytes={info.get('bytes', 0)} stop={info.get('stop_reason')} "
                        f"{time.time() - start:.2f}s"
                    )
                    return
                # 上游没有按 SSE 返回，退化为 JSON -> Anthropic SSE
                raw = resp.read()
                try:
                    j = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    raise CCError(f"upstream returned non-JSON response: {raw[:200]!r}")
                if protocol == "openai-chat":
                    msg = openai_chat_response_to_anthropic(j, model_for_response, provider)
                else:
                    msg = openai_responses_response_to_anthropic(j, model_for_response, provider)
                writer = SSEWriter(self)
                write_anthropic_message_sse(writer, msg)
                state.log(
                    f"RES {status} route={route['alias']} proto={protocol} "
                    f"(json->sse) bytes={writer.bytes} {time.time() - start:.2f}s"
                )
                return

            raw = resp.read()
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                raise CCError(f"upstream returned non-JSON response: {raw[:200]!r}")
            if protocol == "openai-chat":
                msg = openai_chat_response_to_anthropic(j, model_for_response, provider)
            else:
                msg = openai_responses_response_to_anthropic(j, model_for_response, provider)
            payload = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self._headers_sent = True
            self.wfile.write(payload)
            self.wfile.flush()
            state.log(
                f"RES 200 route={route['alias']} proto={protocol} "
                f"bytes={len(payload)} {time.time() - start:.2f}s"
            )
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            raise
        except socket.timeout:
            state.log(f"TIMEOUT route={route['alias']} proto={protocol} {time.time() - start:.2f}s")
            if not getattr(self, "_headers_sent", False):
                try:
                    self._error(504, "api_error", "cc-router: upstream timeout")
                except Exception:
                    pass
            self.close_connection = True
        except Exception as e:
            state.log(
                f"ERROR route={route['alias']} proto={protocol} model={requested!r} "
                f"{time.time() - start:.2f}s: {e!r}\n" + traceback.format_exc()
            )
            if not getattr(self, "_headers_sent", False):
                try:
                    self._error(502, "api_error", f"cc-router: upstream error: {e}")
                except Exception:
                    pass
            self.close_connection = True
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


class RouterServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def router_health(port: int, timeout: float = 0.5):
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status == 200:
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, dict) and data.get("service") == "cc-router":
                return data
    except Exception:
        return None
    return None


def port_open(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def ensure_router(cfg: dict, port: int | None = None) -> dict:
    port = port or effective_port(cfg)
    info = router_health(port)
    if info:
        if info.get("config") and info.get("config") != cfg["path"]:
            raise CCError(
                f"端口 {port} 上已有一个使用其他配置文件的路由器（{info.get('config')}）。\n"
                f"请先运行 `cm router stop`，或设置不同的 CC_ROUTER_PORT。"
            )
        return info
    if port_open(port):
        raise CCError(
            f"127.0.0.1:{port} 已被其他程序占用。\n"
            f"请修改 {cfg['path']} 里的 router_port，或设置环境变量 CC_ROUTER_PORT。"
        )

    ensure_token_file()
    token_file = token_path()
    log_file = log_path()
    try:
        os.makedirs(os.path.dirname(log_file), mode=0o700, exist_ok=True)
    except OSError:
        pass
    try:
        if os.path.getsize(log_file) > 2 * 1024 * 1024:
            os.replace(log_file, log_file + ".1")
    except OSError:
        pass

    script = os.path.realpath(__file__)
    cmd = [
        sys.executable, script, "__router__",
        "--port", str(port),
        "--config", cfg["path"],
        "--token-file", token_file,
        "--log", log_file,
    ]
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except Exception as e:
        raise CCError(f"无法启动本地路由进程: {e}")

    deadline = time.time() + 6.0
    while time.time() < deadline:
        info = router_health(port, timeout=0.4)
        if info:
            return info
        time.sleep(0.08)

    tail = ""
    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            tail = "\n".join(f.read().splitlines()[-15:])
    except Exception:
        pass
    raise CCError(f"本地路由启动失败（端口 {port}）。日志 {log_file}:\n{tail}")


def router_main(argv: list[str]) -> int:
    opts = {}
    i = 0
    while i < len(argv):
        if argv[i].startswith("--") and i + 1 < len(argv):
            opts[argv[i][2:].replace("-", "_")] = argv[i + 1]
            i += 2
        else:
            i += 1
    try:
        port = int(opts.get("port", DEFAULT_PORT))
    except ValueError:
        return 2
    cfg_file = opts.get("config") or config_path()
    tok_file = opts.get("token_file") or token_path()
    log_file = opts.get("log") or log_path()
    try:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), mode=0o700, exist_ok=True)
    except OSError:
        pass

    state = RouterState(cfg_file, tok_file, log_file)
    try:
        state.get_cfg()
    except Exception as e:
        state.log(f"FATAL 配置加载失败: {e}")
        return 1

    try:
        server = RouterServer(("127.0.0.1", port), ProxyHandler)
        server.state = state
    except Exception as e:
        state.log(f"FATAL 监听 127.0.0.1:{port} 失败: {e}")
        return 1

    def _on_signal(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except Exception:
        pass

    state.log(f"router 启动 pid={os.getpid()} port={port} config={cfg_file}")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.server_close()
        except Exception:
            pass
        state.log(f"router 停止 pid={os.getpid()}")
    return 0


# ---------------------------------------------------------------------------
# 启动 Claude Code
# ---------------------------------------------------------------------------

def find_claude_bin() -> str:
    env_bin = os.environ.get("CC_CLAUDE_BIN")
    if env_bin:
        return os.path.abspath(os.path.expanduser(env_bin))

    vdir = Path.home() / ".local" / "share" / "claude" / "versions"
    if vdir.is_dir():
        versions = []
        for p in vdir.iterdir():
            if p.is_file() and os.access(p, os.X_OK):
                m = re.fullmatch(r"(\d+(?:\.\d+)+)", p.name)
                if m:
                    versions.append((tuple(int(x) for x in m.group(1).split(".")), str(p)))
        if versions:
            return max(versions)[1]

    backup = Path.home() / ".local" / "bin" / "claude-real"
    if backup.exists() and os.access(backup, os.X_OK):
        return str(backup)

    skip_dir = str((Path.home() / ".local" / "bin").resolve())
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        try:
            if str(Path(d).resolve()) == skip_dir:
                continue
        except OSError:
            pass
        p = Path(d) / "claude"
        if p.exists() and os.access(p, os.X_OK):
            return str(p)
    raise CCError("找不到真实的 claude 可执行文件（可用环境变量 CC_CLAUDE_BIN 指定，或先安装 Claude Code）")


def exec_claude_raw(args: list[str]):
    claude_bin = find_claude_bin()
    try:
        os.execvpe(claude_bin, [claude_bin] + list(args), os.environ.copy())
    except OSError as e:
        raise CCError(f"启动 claude 失败: {e}")


def build_launch_env(cfg: dict, main_route: dict, port: int, token: str):
    slots = build_slots(cfg, main_route)
    env = {
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
        "ANTHROPIC_AUTH_TOKEN": token,
        "ANTHROPIC_MODEL": env_model_name(main_route),
    }
    for slot in SLOT_ORDER:
        entry = slots[slot]
        r = entry["route"]
        up = slot.upper()
        name, desc = display_slot(cfg, slot, entry, main_route["alias"])
        env[f"ANTHROPIC_DEFAULT_{up}_MODEL"] = env_model_name(r)
        env[f"ANTHROPIC_DEFAULT_{up}_MODEL_NAME"] = name
        env[f"ANTHROPIC_DEFAULT_{up}_MODEL_DESCRIPTION"] = desc

    if cfg.get("subagent_raw"):
        try:
            sub = resolve_route(cfg, cfg["subagent_raw"], allow_unknown=True)
        except CCError:
            sub = slots["haiku"]["route"]
    else:
        sub = slots["haiku"]["route"]
    env["CLAUDE_CODE_SUBAGENT_MODEL"] = env_model_name(sub)
    env["ANTHROPIC_SMALL_FAST_MODEL"] = env_model_name(slots["haiku"]["route"])
    return env, slots, sub


def launch(args: list[str], route_spec: str | None = None):
    cfg = load_config()
    if route_spec:
        main_route = resolve_route(cfg, route_spec, allow_unknown=True)
    else:
        main_route = cfg["routes"][cfg["default"]]
    port = effective_port(cfg)
    token = ensure_token_file()
    ensure_router(cfg, port)

    env_settings, _, _ = build_launch_env(cfg, main_route, port, token)
    settings_json = json.dumps({"env": env_settings}, ensure_ascii=False)

    claude_bin = find_claude_bin()
    child_env = os.environ.copy()
    for k in list(child_env.keys()):
        if k.startswith("ANTHROPIC_") or k in (
            "CLAUDE_CODE_SUBAGENT_MODEL",
            "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX",
            "CLAUDE_CODE_USE_FOUNDRY",
        ):
            child_env.pop(k, None)

    cmd = [claude_bin, "--settings", settings_json] + list(args)
    try:
        os.execvpe(claude_bin, cmd, child_env)
    except OSError as e:
        raise CCError(f"启动 claude 失败: {e}")


# ---------------------------------------------------------------------------
# 配置读写 / 管理命令
# ---------------------------------------------------------------------------

def load_raw_or_init(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise CCError(f"配置格式错误 {path}")
            return raw
        except CCError:
            raise
        except Exception as e:
            raise CCError(f"读取配置失败 {path}: {e}")
    return {"providers": {}, "router_port": DEFAULT_PORT}


def save_raw(path: str, raw: dict):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    data = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def stop_router(port: int) -> bool:
    info = router_health(port)
    if not info:
        return False
    pid = info.get("pid")
    if pid:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, ValueError):
            pass
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not router_health(port, timeout=0.2):
                break
            time.sleep(0.08)
    return True


def cmd_list(args: list[str]) -> int:
    cfg = load_config()
    port = effective_port(cfg)
    info = router_health(port)
    print(f"配置: {cfg['path']}")
    print(f"默认: {cfg['default']}")
    if info:
        print(f"路由: 127.0.0.1:{port} 运行中 (pid {info.get('pid')})")
    else:
        print(f"路由: 127.0.0.1:{port} 未运行（启动 claude 时会自动拉起）")

    for pid, p in cfg["providers"].items():
        if p.get("auth_type") == "none":
            key_state = "无需密钥"
        else:
            key_state = "密钥已设置" if p["api_key"] else "⚠ 未设置密钥"
        print(f"\n● {pid} — {p['name']}  [{p.get('protocol', 'anthropic')} · {p['auth_type']} · {key_state}]")
        print(f"  {p['base_url']}")
        for mk, m in p["models"].items():
            alias = f"{pid}:{mk}"
            mark = "  ← 默认" if alias == cfg["default"] else ""
            up = f"  (upstream: {m['model']})" if m["model"] != mk else ""
            print(f"    {alias:<36} {m['label']}{up}{mark}")

    main_route = cfg["routes"][cfg["default"]]
    slots = build_slots(cfg, main_route)
    print("\n/model 菜单槽位（会话内输入 /model 直接切换）:")
    for slot in SLOT_ORDER:
        e = slots[slot]
        r = e["route"]
        name, desc = display_slot(cfg, slot, e, main_route["alias"])
        kind = "自动" if e.get("auto") else "手动"
        print(f"  {slot:<7} {r['alias']:<36} 显示为: {name}  ({desc}) [{kind}]")

    if cfg.get("subagent_raw"):
        try:
            sub = resolve_route(cfg, cfg["subagent_raw"], allow_unknown=True)
        except CCError:
            sub = slots["haiku"]["route"]
    else:
        sub = slots["haiku"]["route"]
    print(f"  子代理  {sub['alias']}")
    print("\n提示: `cm slot <opus|fable|sonnet|haiku> <route>` 自定义快捷槽位；`cm <route>` 指定启动模型。")
    return 0


def cmd_use(args: list[str]) -> int:
    cfg = load_config()
    if not args:
        print(f"默认路由: {cfg['default']}")
        return 0
    route = resolve_route(cfg, args[0], allow_unknown=False)
    raw = load_raw_or_init(cfg["path"])
    raw["default"] = route["alias"]
    save_raw(cfg["path"], raw)
    print(f"默认路由已设置为: {route['alias']}  ({route['label']})")
    return 0


def cmd_slot(args: list[str]) -> int:
    cfg = load_config()
    if not args or args[0] in ("-h", "--help"):
        main_route = cfg["routes"][cfg["default"]]
        slots = build_slots(cfg, main_route)
        print("当前 /model 槽位（以默认路由启动时）:")
        for slot in SLOT_ORDER:
            e = slots[slot]
            r = e["route"]
            name, desc = display_slot(cfg, slot, e, main_route["alias"])
            kind = "自动" if e.get("auto") else "手动"
            print(f"  {slot:<7} {r['alias']:<36} 显示为: {name}  ({desc}) [{kind}]")
        print("\n用法: cm slot <opus|fable|sonnet|haiku> <route|auto>")
        return 0
    slot = args[0]
    if slot not in SLOT_ORDER:
        raise CCError(f"槽位必须是 {', '.join(SLOT_ORDER)} 之一")
    raw = load_raw_or_init(cfg["path"])
    slots_cfg = raw.setdefault("slots", {})
    if not isinstance(slots_cfg, dict):
        slots_cfg = {}
        raw["slots"] = slots_cfg
    if len(args) == 1:
        main_route = cfg["routes"][cfg["default"]]
        e = build_slots(cfg, main_route)[slot]
        r = e["route"]
        name, desc = display_slot(cfg, slot, e, main_route["alias"])
        print(f"{slot}: {r['alias']}  ({name}) [{'自动' if e.get('auto') else '手动'}]")
        return 0
    spec = args[1]
    if spec in ("auto", "reset", "default"):
        slots_cfg.pop(slot, None)
        if not slots_cfg:
            raw.pop("slots", None)
        save_raw(cfg["path"], raw)
        print(f"{slot} 槽位已恢复自动分配")
        return 0
    route = resolve_route(cfg, spec, allow_unknown=False)
    slots_cfg[slot] = route["alias"]
    save_raw(cfg["path"], raw)
    print(f"{slot} 槽位 = {route['alias']}  ({route['label']})")
    return 0


def cmd_add(args: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cm add",
        description="添加或更新一个端点。模型规格: [key=]upstream[|显示名]",
        epilog="示例: cm add kimi --key sk-xxx                 # 使用 Anthropic 模板添加 Kimi 全部模型\n"
               "      cm add deepseek-openai --key sk-xxx       # 使用 OpenAI 兼容模板\n"
               "      cm add openai --key sk-xxx                # OpenAI Responses API\n"
               "      cm add myapi --protocol openai-chat --base-url https://example.com/v1 --key sk-xxx --model my-model\n"
               "      cm add ollama --model qwen3-coder         # 本地 Ollama（无需 --key）",
    )
    parser.add_argument("name")
    parser.add_argument("--template", help="指定内置模板名（默认与 name 同名时自动匹配）")
    parser.add_argument("--protocol", "--api", dest="protocol",
                        help="协议: anthropic / openai-chat / openai-responses（也可写 openai / responses）")
    parser.add_argument("--base-url", dest="base_url")
    parser.add_argument("--key")
    parser.add_argument("--auth", choices=["bearer", "x-api-key", "api-key", "both", "header", "none"])
    parser.add_argument("--name", dest="label", help="端点的显示名称")
    parser.add_argument("--model", action="append", default=[],
                        help="模型规格: [key=]upstream[|显示名]，可重复")
    parser.add_argument("--default", action="store_true", help="将该端点第一个模型设为默认路由")
    parser.add_argument("--replace-models", action="store_true", help="替换该端点原有模型列表")
    parser.add_argument("--max-tokens-field", help='发送 max_tokens 的字段名（如 max_completion_tokens）')
    parser.add_argument("--reasoning-effort", help="固定发送的 reasoning_effort（low/medium/high 等）")
    parser.add_argument("--map-effort", action="store_true", help="把 Claude Code 的 effort 映射为 reasoning_effort")
    parser.add_argument("--no-thinking", action="store_true", help="不把上游 reasoning 内容显示为 thinking 块")
    parser.add_argument("--no-stream-options", action="store_true", help="OpenAI Chat 流式请求不发送 stream_options")
    parser.add_argument("--extra-json", help="合并进上游请求体的额外 JSON 对象")
    ns = parser.parse_args(args)

    pid = ns.name.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", pid):
        raise CCError("provider 名称只能包含字母、数字以及 . _ -")

    tpl_name = ns.template or (pid if pid in TEMPLATES else None)
    tpl = TEMPLATES.get(tpl_name) if tpl_name else None
    if ns.template and not tpl:
        raise CCError(f"没有模板 {ns.template!r}。可用模板: {', '.join(TEMPLATES)}")

    path = config_path()
    raw = load_raw_or_init(path)
    providers = raw.setdefault("providers", {})
    if not isinstance(providers, dict):
        raise CCError("配置中的 providers 应为对象")
    existing_raw = providers.get(pid)
    had_existing = isinstance(existing_raw, dict) and bool(existing_raw)
    existing = existing_raw if isinstance(existing_raw, dict) else {}
    providers[pid] = existing

    base_url = ns.base_url or existing.get("base_url") or (tpl["base_url"] if tpl else None)
    if not base_url:
        raise CCError("缺少 --base-url（且没有可用的内置模板）")
    protocol_raw = (
        ns.protocol
        or existing.get("protocol")
        or existing.get("api_type")
        or existing.get("api")
        or existing.get("wire_api")
        or (tpl.get("protocol") if tpl else "anthropic")
    )
    protocol = normalize_protocol(protocol_raw, "anthropic")
    auth_type = (
        ns.auth
        or existing.get("auth_type")
        or existing.get("auth")
        or (tpl.get("auth_type") if tpl else "bearer")
    )
    auth_type = str(auth_type).lower()
    api_key = (
        ns.key
        or existing.get("api_key")
        or existing.get("auth_token")
        or existing.get("key")
        or ""
    )
    if auth_type != "none" and not api_key:
        raise CCError("缺少 --key（本地/无认证端点可加 --auth none）")
    label = ns.label or existing.get("name") or (tpl["name"] if tpl else pid)

    existing["name"] = label
    existing["protocol"] = protocol
    existing["base_url"] = base_url
    existing["api_key"] = api_key
    existing["auth_type"] = auth_type
    for legacy in ("auth_token", "key", "auth", "baseUrl", "api_type", "api", "wire_api"):
        existing.pop(legacy, None)

    # 新建端点时沿用模板里的高级选项
    if not had_existing and tpl:
        for opt in (
            "headers", "timeout", "max_tokens_field", "stream_options", "extra_body",
            "emit_thinking", "map_effort", "reasoning_effort", "store",
            "auth_header", "auth_prefix",
        ):
            if opt in tpl and opt not in existing:
                existing[opt] = tpl[opt]

    if ns.max_tokens_field:
        existing["max_tokens_field"] = ns.max_tokens_field
    if ns.reasoning_effort is not None:
        if ns.reasoning_effort.strip():
            existing["reasoning_effort"] = ns.reasoning_effort.strip()
        else:
            existing.pop("reasoning_effort", None)
    if ns.map_effort:
        existing["map_effort"] = True
    if ns.no_thinking:
        existing["emit_thinking"] = False
    if ns.no_stream_options:
        existing["stream_options"] = False
    if ns.extra_json:
        try:
            extra_obj = json.loads(ns.extra_json)
        except Exception as e:
            raise CCError(f"--extra-json 不是有效 JSON: {e}")
        if not isinstance(extra_obj, dict):
            raise CCError("--extra-json 必须是 JSON 对象")
        base_extra = existing.get("extra_body")
        if not isinstance(base_extra, dict):
            base_extra = {}
        base_extra.update(extra_obj)
        existing["extra_body"] = base_extra

    models = existing.get("models")
    if not isinstance(models, dict):
        models = {}
    if ns.replace_models:
        models = {}

    added = []
    if ns.model:
        for spec in ns.model:
            key, m = parse_model_spec(spec, label)
            models[key] = m
            added.append(key)
    elif tpl and (not models or ns.replace_models):
        for item in tpl["models"]:
            if isinstance(item, str):
                key, up, ml = item, item, item
            elif len(item) >= 3:
                key, up, ml = item
            else:
                key, up = item[0], item[1]
                ml = item[1]
            models[key] = {"model": up, "label": ml, "description": label}
            added.append(key)

    if not models:
        if tpl and not tpl.get("models"):
            raise CCError("该模板没有预置模型，请用 --model 指定（例如 --model your-model-id）")
        raise CCError("没有模型：请用 --model 指定，或使用内置模板")
    existing["models"] = models

    raw.setdefault("router_port", DEFAULT_PORT)
    first_key = added[0] if added else next(iter(models))
    if ns.default or not raw.get("default"):
        raw["default"] = f"{pid}:{first_key}"
    save_raw(path, raw)

    print(f"已保存 {path}")
    print(f"端点: {pid} — {label}  ({protocol}, {base_url}, auth={auth_type})")
    if added:
        for k in added:
            print(f"  + {pid}:{k} -> {models[k].get('model', k)}")
    else:
        print("  (沿用原有模型列表)")
    print(f"默认路由: {raw['default']}")
    print("端点/模型改动会被本地路由自动热加载（无需重启 router）。可运行 `cm test <route>` 验证连通性。")
    return 0


def cmd_test(args: list[str]) -> int:
    cfg = load_config()
    spec = args[0] if args and not args[0].startswith("-") else None
    if spec:
        route = resolve_route(cfg, spec, allow_unknown=True)
    else:
        route = cfg["routes"][cfg["default"]]
    provider = route["provider"]
    protocol = provider.get("protocol", "anthropic")

    print(f"测试 {route['alias']} -> {provider['base_url']} "
          f"(protocol={protocol}, upstream model={route['upstream']}, auth={provider['auth_type']}) ...")
    start = time.time()
    conn = None
    try:
        if protocol == "anthropic":
            scheme, host, port, path, query = parse_upstream(provider["base_url"], "/v1/messages")
            if query:
                path = f"{path}?{query}"
            headers = {
                "Content-Type": "application/json",
                "anthropic-version": "2023-06-01",
                "Accept-Encoding": "identity",
            }
            apply_auth(headers, provider)
            body = json.dumps({
                "model": route["upstream"],
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "Reply with OK"}],
            }).encode("utf-8")
        else:
            synth = {
                "model": route["alias"],
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "Reply with OK"}],
                "stream": False,
            }
            if protocol == "openai-chat":
                payload = anthropic_to_openai_chat(synth, provider, route["upstream"])
                payload["stream"] = False
            else:
                payload = anthropic_to_openai_responses(synth, provider, route["upstream"])
                payload["stream"] = False
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            scheme, host, port, path, query = parse_provider_endpoint(provider, protocol)
            if query:
                path = f"{path}?{query}"
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            }
            apply_auth(headers, provider)

        conn = send_upstream_request(
            scheme, host, port, path, min(provider["timeout"], 60.0), body, headers
        )
        resp = conn.getresponse()
        data = resp.read()
        dur = time.time() - start
        text = data.decode("utf-8", "replace")
        print(f"HTTP {resp.status} {resp.reason}  ({dur:.2f}s)")
        if resp.status == 200:
            try:
                j = json.loads(text)
                if protocol == "anthropic":
                    parts = []
                    for b in j.get("content", []) or []:
                        if isinstance(b, dict) and isinstance(b.get("text"), str):
                            parts.append(b["text"])
                    print(f"响应 model={j.get('model')!r} usage={j.get('usage')} text={' '.join(parts)[:200]!r}")
                else:
                    if protocol == "openai-chat":
                        msg = openai_chat_response_to_anthropic(j, route["alias"], provider)
                    else:
                        msg = openai_responses_response_to_anthropic(j, route["alias"], provider)
                    parts = [
                        b.get("text", "") for b in msg.get("content", [])
                        if isinstance(b, dict) and b.get("type") == "text"
                    ]
                    tools = [
                        b.get("name") for b in msg.get("content", [])
                        if isinstance(b, dict) and b.get("type") == "tool_use"
                    ]
                    print(f"响应 model={msg.get('model')!r} usage={msg.get('usage')} "
                          f"stop={msg.get('stop_reason')} text={' '.join(parts)[:200]!r}"
                          + (f" tools={tools}" if tools else ""))
            except Exception:
                print(text[:300])
            return 0
        print(text[:1000])
        return 1
    except Exception as e:
        print(f"请求失败: {e!r}")
        return 1
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def cmd_templates(args: list[str]) -> int:
    filt = args[0].strip().lower() if args and not args[0].startswith("-") else None
    if filt in _PROTOCOL_ALIASES:
        filt = _PROTOCOL_ALIASES[filt]
    print("内置端点模板（支持 Anthropic Messages / OpenAI Chat Completions / OpenAI Responses）：\n")
    shown = 0
    for tid, t in TEMPLATES.items():
        proto = normalize_protocol(t.get("protocol"), "anthropic")
        if filt and filt not in (tid.lower(), proto):
            continue
        shown += 1
        raw_models = t.get("models") or []
        names = []
        for m in raw_models:
            if isinstance(m, (tuple, list)):
                names.append(str(m[0]))
            else:
                names.append(str(m))
        models = ", ".join(names) if names else "(需用 --model 指定)"
        extras = []
        if t.get("map_effort"):
            extras.append("map_effort")
        if t.get("max_tokens_field"):
            extras.append("max_tokens_field=" + str(t["max_tokens_field"]))
        if t.get("stream_options") is False:
            extras.append("stream_options=false")
        if t.get("emit_thinking") is False:
            extras.append("emit_thinking=false")
        extra_s = ("   [" + ", ".join(extras) + "]") if extras else ""
        print(f"● {tid} — {t['name']}{extra_s}")
        print(f"  protocol: {proto}   auth: {t['auth_type']}")
        print(f"  base_url: {t['base_url']}")
        print(f"  models:   {models}\n")
    if not shown:
        print(f"没有匹配的模板: {filt!r}。可用 protocol: anthropic / openai-chat / openai-responses\n")
    print("添加示例:")
    print("  cm add kimi --key sk-xxx")
    print("  cm add deepseek-openai --key sk-xxx")
    print("  cm add openai --key sk-xxx")
    print("  cm add ollama --model qwen3-coder")
    print("  cm add myapi --protocol openai-chat --base-url https://example.com/v1 --key sk-xxx --model my-model")
    return 0


def cmd_router(args: list[str]) -> int:
    sub = args[0] if args else "status"
    cfg = load_config()
    port = effective_port(cfg)
    if sub == "status":
        info = router_health(port)
        if info:
            print(f"router 运行中: pid={info.get('pid')} 端口={port} 路由数={info.get('routes')} 配置={info.get('config')}")
            return 0
        print(f"router 未运行（端口 {port}）")
        return 1
    if sub == "start":
        info = ensure_router(cfg, port)
        print(f"router 已启动: pid={info.get('pid')} 端口={port}")
        return 0
    if sub == "stop":
        if stop_router(port):
            print(f"router 已停止（端口 {port}）")
        else:
            print(f"router 未运行（端口 {port}）")
        return 0
    if sub == "restart":
        stop_router(port)
        info = ensure_router(cfg, port)
        print(f"router 已重启: pid={info.get('pid')} 端口={port}")
        return 0
    raise CCError("用法: cm router status|start|stop|restart")


def cmd_pick(args: list[str]) -> int:
    cfg = load_config()
    routes = list(cfg["routes"].values())
    if not sys.stdin.isatty():
        print("非交互式终端，无法 pick；请直接使用 `cm <route>`。可用路由:")
        for r in routes:
            print(f"  {r['alias']:<36} {r['label']}  [{r['provider']['name']}]")
        return 1
    print("选择要启动的模型:")
    for i, r in enumerate(routes, 1):
        mark = "  (默认)" if r["alias"] == cfg["default"] else ""
        print(f"  {i:>2}) {r['alias']:<36} {r['label']}  [{r['provider']['name']}]{mark}")
    while True:
        try:
            ans = input(f"输入编号 1-{len(routes)}（q 取消）: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 1
        if ans.lower() in ("q", "quit", ""):
            return 1
        if ans.isdigit() and 1 <= int(ans) <= len(routes):
            chosen = routes[int(ans) - 1]
            break
        print("无效编号，请重试")
    launch(list(args), chosen["alias"])
    return 0


def cmd_edit(args: list[str]) -> int:
    path = Path(config_path())
    if not path.exists():
        raise CCError(f"配置文件不存在: {path}")
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
    cmd = shlex.split(editor) + [str(path)]
    try:
        os.execvp(cmd[0], cmd)
    except OSError as e:
        raise CCError(f"无法启动编辑器 {editor!r}: {e}")
    return 0


MGMT = {
    "list": cmd_list,
    "ls": cmd_list,
    "use": cmd_use,
    "slot": cmd_slot,
    "slots": cmd_slot,
    "add": cmd_add,
    "test": cmd_test,
    "templates": cmd_templates,
    "router": cmd_router,
    "pick": cmd_pick,
    "edit": cmd_edit,
}


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    try:
        if argv and argv[0] == "__router__":
            return router_main(argv[1:])

        as_claude = False
        if argv and argv[0] == "--as-claude":
            as_claude = True
            argv = argv[1:]

        if os.environ.get("CC_BYPASS") in ("1", "true", "yes"):
            exec_claude_raw(argv)

        if as_claude:
            # 版本、帮助、自带子命令直接透传，不启动 router
            if argv and (argv[0] in ("--version", "-v", "--help", "-h") or (
                not argv[0].startswith("-") and argv[0] in BYPASS_SUBCOMMANDS
            )):
                exec_claude_raw(argv)
        else:
            if argv and argv[0] in ("help", "--help", "-h"):
                print(HELP_TEXT)
                return 0
            if argv and argv[0] in ("--version", "-v"):
                print(f"claude-multi {VERSION} (Claude Code multi-provider launcher)")
                return 0

        # cc 管理命令
        if not as_claude and argv and argv[0] in MGMT:
            return MGMT[argv[0]](argv[1:])

        # Claude Code 自带子命令透传（无论从 cc 还是 claude 启动）
        if argv and not argv[0].startswith("-") and argv[0] in BYPASS_SUBCOMMANDS:
            exec_claude_raw(argv)

        # `cm <route> [claude args...]`：第一个参数是路由时选中它
        route_spec = None
        if not as_claude and argv and not argv[0].startswith("-"):
            try:
                cfg = load_config()
                route = resolve_route(cfg, argv[0], allow_unknown=True)
                route_spec = route["alias"]
                argv = argv[1:]
            except CCError:
                pass

        launch(argv, route_spec)
        return 0
    except CCError as e:
        print(f"claude-multi: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
