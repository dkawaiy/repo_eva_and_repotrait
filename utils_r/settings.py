import os
from concurrent.futures.thread import ThreadPoolExecutor
from enum import Enum
from typing import Any, Optional

from decouple import config
from loguru import logger



class LogLevel(str,Enum):
    DEBUG = 'DEBUG'
    INFO = 'INFO'
    WARNING = 'WARNING'
    ERROR = 'ERROR'
    CRITICAL = 'CRITICAL'


class ProjectSettings:
    log_level: LogLevel = config('LOG_LEVEL', default=LogLevel.INFO)
    llm_thread_pool: ThreadPoolExecutor = config(
        'THREADS',
        cast=lambda x: ThreadPoolExecutor(int(x)),
        default=os.cpu_count() * 4)
    test = []


class ChatCompletionSettings:
    # 环境变量写入密钥
    openai_api_key: str = config('OPENAI_API_KEY')
    # .env文件配置
    openai_base_url: str = config('OPENAI_BASE_URL')
    request_timeout: int = config('MODEL_TIMEOUT', cast=int, default=60)
    model: str = config('MODEL')
    temperature: float = config('MODEL_TEMPERATURE', cast=float, default=0)
    seed: Optional[int] = config('MODEL_SEED', default='', cast=lambda value: int(value) if value.strip() else None)
    language: str = config('MODEL_LANGUAGE', default='Chinese')
    history_max: int = config('HISTORY_MAX', cast=int, default=-1)


logger.add('logs/application.log', level=ProjectSettings.log_level, rotation='1 day', retention='7 days',
           encoding='utf-8', filter=lambda record: not record['message'].startswith(('[SimpleLLM]', '[ToolsLLM]')))
logger.add('logs/llm.log', level=LogLevel.DEBUG, rotation='1 day', retention='3 days',
           encoding='utf-8', filter=lambda record: record['message'].startswith(('[SimpleLLM]', '[ToolsLLM]')))
