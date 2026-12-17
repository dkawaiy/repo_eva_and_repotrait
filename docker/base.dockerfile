FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

ARG JOERN_URL=https://github.com/joernio/joern/releases/download/v4.0.353/joern-cli.zip
ARG NPM_REGISTRY=https://registry.npmmirror.com
ARG RUSTUP_DIST_SERVER=https://rsproxy.cn
ARG RUSTUP_UPDATE_ROOT=https://rsproxy.cn/rustup

# 配置阿里云镜像源
RUN if [ -f /etc/apt/sources.list.d/ubuntu.sources ]; then \
        sed -i 's@archive.ubuntu.com@mirrors.aliyun.com@g' /etc/apt/sources.list.d/ubuntu.sources && \
        sed -i 's@security.ubuntu.com@mirrors.aliyun.com@g' /etc/apt/sources.list.d/ubuntu.sources; \
    elif [ -f /etc/apt/sources.list ]; then \
        sed -i 's@archive.ubuntu.com@mirrors.aliyun.com@g' /etc/apt/sources.list && \
        sed -i 's@security.ubuntu.com@mirrors.aliyun.com@g' /etc/apt/sources.list; \
    fi

# 安装基础系统依赖、JDK 21、Python 3.12、Universal Ctags 与编译工具链
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        pkg-config \
        libssl-dev \
        ca-certificates \
        curl \
        wget \
        git \
        unzip \
        zip \
        bzip2 \
        xz-utils \
        gzip \
        universal-ctags \
        openjdk-21-jdk \
        python3.12 \
        python3.12-venv && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# 安装 Joern，保留 C/C++、Java、JS/TS、Kotlin 前端，清理不需要的前端
ENV JOERN_HOME=/joern
ENV PATH="${JOERN_HOME}:${PATH}"

RUN curl -fSL --retry 5 --retry-delay 5 "${JOERN_URL}" -o joern-cli.zip && \
    unzip -q joern-cli.zip && \
    mv joern-cli "${JOERN_HOME}" && \
    rm -rf joern-cli.zip \
        "${JOERN_HOME}/frontends/csharpsrc2cpg" \
        "${JOERN_HOME}/frontends/ghidra2cpg" \
        "${JOERN_HOME}/frontends/gosrc2cpg" \
        "${JOERN_HOME}/frontends/swiftsrc2cpg" \
        "${JOERN_HOME}/frontends/pysrc2cpg" \
        "${JOERN_HOME}/frontends/rubysrc2cpg" \
        "${JOERN_HOME}/frontends/php2cpg" \
        "${JOERN_HOME}/frontends/jimple2cpg" && \
    chmod +x "${JOERN_HOME}/joern"

# 安装 Node.js 22 LTS（适配 ts-morph@27 与 arkanalyzer）与 ArkAnalyzer
ENV ARKANALYZER_HOME=/arkanalyzer

RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && \
    apt-get install -y --no-install-recommends nodejs && \
    npm config set registry "${NPM_REGISTRY}" && \
    npm install -g typescript@5.9.3 && \
    git clone --depth 1 https://gitcode.com/openharmony-sig/arkanalyzer.git "${ARKANALYZER_HOME}" && \
    if [ -f "${ARKANALYZER_HOME}/package.json" ]; then \
        cd "${ARKANALYZER_HOME}" && \
        npm install --unsafe-perm && \
        npm install --no-save --unsafe-perm typescript@5.9.3; \
    fi && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# 安装 Rust 工具链（rust_analyzer 使用 Rust 2024 edition，需 rustc >= 1.85）
ENV CARGO_HOME=/root/.cargo
ENV RUSTUP_HOME=/root/.rustup
ENV PATH="${CARGO_HOME}/bin:${PATH}"

RUN export RUSTUP_DIST_SERVER="${RUSTUP_DIST_SERVER}" && \
    export RUSTUP_UPDATE_ROOT="${RUSTUP_UPDATE_ROOT}" && \
    curl --proto '=https' --tlsv1.2 -sSf https://rsproxy.cn/rustup-init.sh | sh -s -- -y --profile minimal --default-toolchain stable && \
    mkdir -p "${CARGO_HOME}" && \
    printf '[source.crates-io]\nreplace-with = "rsproxy-sparse"\n[source.rsproxy-sparse]\nregistry = "sparse+https://rsproxy.cn/index/"\n[net]\ngit-fetch-with-cli = true\n' > "${CARGO_HOME}/config.toml" && \
    rustc --version && \
    cargo --version
