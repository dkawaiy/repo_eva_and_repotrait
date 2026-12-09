from enum import Enum
from typing import List, Literal, Optional, Tuple, Union
import json

from pydantic import BaseModel, Field, field_validator

from core.model import DomainModel, SoftwareProfile
from utils import normalize_languages

RepoLanguageSpec = Union[str, List[str]]


class TaskStatus(str, Enum):
    """异步任务状态。"""

    received = "received"
    processing = "processing"
    succeeded = "succeeded"
    failed = "failed"


class AutoProfileTaskRequest(BaseModel):
    """对外服务的异步任务请求：自动画像 + 自动演化 + 返回新模型。"""

    id: str = Field(..., description="任务 ID（由调用方生成，用于幂等与查询）")
    domain_model: Union[str, dict] = Field(..., description="领域模型JSON格式文本或对象")
    mode: Optional[Literal["evaluate", "evolve", "review"]] = Field(
        None, description="evaluate 按固定标准评估，evolve 直接演化，review 只生成待确认的候选模型",
    )
    allow_bootstrap: bool = Field(
        True,
        description="features 为空且本地无同名模型时，是否允许用仓库文档冷启动；默认 true，显式 false 时禁用冷启动",
    )
    repo_urls: List[Tuple[str, RepoLanguageSpec]] = Field(
        ...,
        min_length=1,
        description="一批软件仓库源码的地址列表以及软件对应语言（支持单语言字符串或语言数组）",
    )
    auto_detect_hybrid: bool = Field(
        False,
        description="单语言输入时是否自动探测混合栈；默认 false（严格按所选语言扫描）",
    )
    callback: Optional[str] = Field(
        None,
        description="任务完成后后端向该 URL POST",
    )

    @field_validator("repo_urls", mode="before")
    @classmethod
    def _coerce_repo_urls(cls, value):
        if not isinstance(value, list):
            return value
        normalized = []
        for item in value:
            if isinstance(item, dict):
                url = item.get("url") if "url" in item else item.get("repo_url")
                lang_spec = item.get("languages") if "languages" in item else item.get("language")
                normalized.append((url, lang_spec))
            else:
                normalized.append(item)
        return normalized

    @field_validator("repo_urls", mode="after")
    @classmethod
    def _validate_repo_urls(cls, value: List[Tuple[str, RepoLanguageSpec]]):
        cleaned: List[Tuple[str, RepoLanguageSpec]] = []
        for idx, (repo_url, lang_spec) in enumerate(value):
            if not isinstance(repo_url, str) or not repo_url.strip():
                raise ValueError(f"repo_urls[{idx}][0] must be a non-empty URL string")
            langs = normalize_languages(language=lang_spec)
            if isinstance(lang_spec, list):
                cleaned.append((repo_url.strip(), [lang.render for lang in langs]))
            else:
                cleaned.append((repo_url.strip(), langs[0].render))
        return cleaned



class TaskAck(BaseModel):
    """任务回执：立即返回，表示已接收并进入后台处理。"""

    id: str = Field(..., description="任务 ID")
    status: TaskStatus = Field(..., description="任务状态，通常为 received")
    message: str = Field(..., description="提示信息")


class AutoProfileTaskResult(BaseModel):
    """任务最终结果：自动画像 +（如有未匹配则自动演化）+ 重画像 + 新模型。"""

    id: str = Field(..., description="任务 ID")
    status: TaskStatus = Field(..., description="最终状态：succeeded/failed")
    message: str = Field(..., description="结果说明")
    domain_model_name: Optional[str] = Field(None, description="本次画像使用的领域模型名称")
    domain_model_version: Optional[str] = Field(None, description="本次画像使用的领域模型版本")
    profiles: List[SoftwareProfile] = Field(default_factory=list, description="画像结果（最终版本）")
    evolved_domain_model: Optional[DomainModel] = Field(None, description="最终领域模型（可能未变更）")
    evolve_applied: bool = Field(False, description="是否实际对模型做出了变更")
    metric_results: List[str] = Field(default_factory=list, description="各软件画像的度量结果")
    error: Optional[str] = Field(None, description="失败时的错误信息")
    #input_docs: List[InputDocRef] = Field(default_factory=list, description="输入文档引用")

class AutoProfileTaskResult_t(BaseModel):
    """任务最终结果：自动画像 +（如有未匹配则自动演化）+ 重画像 + 新模型。"""

    id: str = Field(..., description="任务 ID")
    status: TaskStatus = Field(..., description="最终状态：succeeded/failed")
    message: str = Field(..., description="结果说明")
    domain_model_name: Optional[str] = Field(None, description="本次画像使用的领域模型名称")
    domain_model_version: Optional[str] = Field(None, description="本次画像使用的领域模型版本")
    profiles: dict[str, SoftwareProfile] = Field(default_factory=dict, description="画像结果（最终版本）")
    metric_results: dict[str, dict] = Field(default_factory=dict, description="按软件标识索引的度量结果")
    evolved_domain_model: Optional[DomainModel] = Field(None, description="最终领域模型（可能未变更）")
    candidate_domain_model: Optional[DomainModel] = Field(None, description="待平台用户确认的候选模型")

class InputDocRef(BaseModel):
    """单个输入文档的引用信息：用于把 doc_url 与 profiles 内 software_name 对齐。"""

    index: int = Field(..., ge=0, description="在 doc_urls 中的顺序")
    doc_url: str = Field(..., description="输入文档 URL")
    doc_id: str = Field(..., description="doc_url 的 hash（用于唯一标识）")
    software_name: str = Field(..., description="该文档对应的画像 software_name")


AutoProfileTaskResult.model_rebuild()
