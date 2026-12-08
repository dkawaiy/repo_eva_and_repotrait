from dataclasses import field
from enum import Enum
from typing import Optional, List, Dict, Union

from pydantic import BaseModel, model_validator

from utils import LangEnum, normalize_languages


class RATask(BaseModel):
    id: str  # ID
    repo: str  # 仓库OSS地址
    callback: str  # 回调URL
    language: Union[str, List[str]] = LangEnum.cpp.render  # 语言（兼容单字符串或语言数组）
    languages: Optional[List[str]] = None  # 可选多语言数组（非空时优先于 language）
    auto_detect_hybrid: bool = False  # 单语言输入时是否自动探测混合栈，默认关闭
    name: str = ''

    @model_validator(mode='after')
    def _validate_languages(self):
        resolved = normalize_languages(language=self.language, languages=self.languages)
        if self.languages is not None:
            self.languages = [lang.render for lang in resolved]
        if isinstance(self.language, list):
            if self.languages is None:
                self.language = [lang.render for lang in resolved]
            else:
                self.language = [lang.render for lang in normalize_languages(language=self.language)]
        elif self.languages is None:
            self.language = resolved[0].render
        return self

    def resolved_languages(self) -> List[LangEnum]:
        return normalize_languages(language=self.language, languages=self.languages)


class RAStatus(Enum):
    received = 0
    success = 1
    fail = 2
    function_fail = 3
    clazz_fail = 4
    module_fail = 5
    repo_fail = 6


class RAResult(BaseModel):
    id: str
    status: int
    message: str = ''
    score: Optional[int] = None
    result: Optional[str] = None


class EvaResult(BaseModel):
    functions: List[Dict]
    classes: List[Dict]
    modules: List[Dict]
    repo: List[Dict]
    languages: Optional[List[str]] = None
    detected_languages: Optional[List[str]] = None


class CompReq(BaseModel):
    results: List[str]
    requestId: str
    callback: str
    names: List[str] = field(default_factory=lambda: ['software1', 'software2'])


class CompResult(BaseModel):
    requestId: str
    status: int
    message: str
    result: Optional[str] = None
