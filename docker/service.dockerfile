ARG BASE_IMAGE=applerodite/repohcl-base
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

WORKDIR /root/

ENV VIRTUAL_ENV=/root/venv
ENV PATH="${VIRTUAL_ENV}/bin:${PATH}"

# 1. 安装 Python 依赖
COPY requirements.txt .

RUN python3.12 -m venv "${VIRTUAL_ENV}" && \
    pip config set global.index-url "${PIP_INDEX_URL}" && \
    pip install --no-cache-dir --retries 10 --timeout 60 -r requirements.txt

# 2. 预装 TypeScript / JavaScript 解析器依赖（metrics/node_modules）
COPY metrics/package.json metrics/package-lock.json /root/metrics/

RUN cd /root/metrics && npm ci --unsafe-perm

# 3. 编译 Rust 分析器（rust_analyzer）
COPY rust_analyzer /root/rust_analyzer

RUN cd /root/rust_analyzer && \
    cargo build --release && \
    ./target/release/rust_analyzer --version

# 4. 复制其余项目源码并同步 ArkTS 解析脚本
COPY . .

RUN cp /root/metrics/arkts_parse.ts "${ARKANALYZER_HOME}/arkts_parse.ts"

# 5. 预下载 SentenceTransformer 嵌入模型（与线上容器缓存一致），之后开启离线模式
ARG HF_ENDPOINT=https://hf-mirror.com
ARG PRELOADED_HF_CACHE_URL=""
ENV HF_ENDPOINT=${HF_ENDPOINT}
ENV HF_HUB_DISABLE_XET=1

RUN if [ -n "${PRELOADED_HF_CACHE_URL}" ]; then \
        mkdir -p /root/.cache/huggingface && \
        curl -fSL "${PRELOADED_HF_CACHE_URL}" | tar -xz -C /root/.cache/huggingface && \
        TRANSFORMERS_OFFLINE=1 HF_HUB_OFFLINE=1 python3 -c "from sentence_transformers import SentenceTransformer; \
            [SentenceTransformer(m) for m in ( \
                'all-MiniLM-L6-v2', \
                'paraphrase-multilingual-MiniLM-L12-v2', \
                'tomaarsen/static-retrieval-mrl-en-v1' \
            )]"; \
    else \
        python3 -c "from sentence_transformers import SentenceTransformer; \
            [SentenceTransformer(m) for m in ( \
                'all-MiniLM-L6-v2', \
                'paraphrase-multilingual-MiniLM-L12-v2', \
                'tomaarsen/static-retrieval-mrl-en-v1' \
            )]"; \
    fi

ENV TRANSFORMERS_OFFLINE=1
ENV HF_HUB_OFFLINE=1

EXPOSE 31000

CMD ["uvicorn", "service:app", "--host", "0.0.0.0", "--port", "31000"]
