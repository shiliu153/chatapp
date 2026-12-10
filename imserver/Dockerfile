# 本文件用了 `RUN --mount=type=cache`(apt 缓存挂载),需要 BuildKit
#(Docker 23+ 默认开启;老引擎请 DOCKER_BUILDKIT=1)。首行故意不写 `# syntax=` 指令:
# 那条会去拉 docker/dockerfile 前端镜像,网络不好时反而多一个失败点。
# L-3:base 钉「tag + 多架构 index digest」—— 上游 ubuntu:24.04 是滚动 tag,被重推就会
# 悄悄换掉构建基线。两个 stage 必须用同一个 digest(否则 build 与 runtime 的 libssl3 等
# 运行库版本可能不一致);升 Ubuntu 点版本时**两处一起改**,recipe 见 docs/ops/imserver.md §1.2。
FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS build
ENV DEBIAN_FRONTEND=noninteractive
# apt:5 轮重试 + BuildKit 缓存挂载(口径见 docs/ops/imserver.md §1.2「构建失败的处置」)。
# 为什么需要重试:构建容器直连 archive.ubuntu.com 会 502 / 超时(2026-11-21、2026-12-10 两次实测,
# 一次连续四轮失败);而 https 镜像站在 ca-certificates 装好之前会 Certificate verification failed,
# 所以换源只能走 http —— APT_MIRROR 传主机名(如 mirrors.aliyun.com),留空保持官方源。
# 为什么用缓存挂载:/var/cache/apt 与 /var/lib/apt 挂在 cache 上,重试与重建之间不必重下 deb,
# 也不能被镜像层固化(所以最后仍然 rm -rf /var/lib/apt/lists/*,把索引清掉)。
# 为什么失败必须真失败:任何一轮都成功才置 ok=1;5 轮全败就 exit 1 —— 不许用 echo/sleep 把退出码吞掉,
# 那样会得到一个「构建成功但缺依赖」的镜像,比红更糟。
ARG APT_MIRROR=""
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    set -eux; \
    if [ -n "$APT_MIRROR" ]; then \
        sed -i -e "s|http://archive.ubuntu.com/ubuntu|http://$APT_MIRROR/ubuntu|g" \
               -e "s|http://security.ubuntu.com/ubuntu|http://$APT_MIRROR/ubuntu|g" \
               /etc/apt/sources.list.d/*.sources /etc/apt/sources.list 2>/dev/null || true; \
    fi; \
    ok=""; \
    for i in 1 2 3 4 5; do \
        if apt-get -o Acquire::Retries=3 update \
           && apt-get -o Acquire::Retries=3 install -y --no-install-recommends --fix-missing \
                build-essential cmake ninja-build pkg-config \
                libboost-all-dev nlohmann-json3-dev libssl-dev \
                libmysqlclient-dev libhiredis-dev; then \
            ok=1; break; \
        fi; \
        echo "apt 第 $i 轮失败,5 秒后重试" >&2; sleep 5; \
    done; \
    [ "$ok" = "1" ] || { echo "apt 连续 5 轮都失败,放弃" >&2; exit 1; }; \
    rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY . .
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DIM_BUILD_TESTS=OFF \
 && cmake --build build

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
ENV DEBIAN_FRONTEND=noninteractive
# curl 是运行镜像的必需依赖,不是顺手装的工具:compose 里 imserver 的 healthcheck 就是
# `curl -fsS http://127.0.0.1:9101/internal/healthz`(见 deploy/docker-compose.yml.tmpl),
# 缺了它容器永远被判 unhealthy → nginx 的 depends_on: service_healthy 不满足 → nginx 起不来。
# 所以别把 curl 当成「没人用」删掉(2026-11-13 实测事故,issue #289)。
# 与 build stage 同一套重试 + 缓存挂载口径(见上面的注释与 docs/ops/imserver.md §1.2)。
ARG APT_MIRROR=""
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    set -eux; \
    if [ -n "$APT_MIRROR" ]; then \
        sed -i -e "s|http://archive.ubuntu.com/ubuntu|http://$APT_MIRROR/ubuntu|g" \
               -e "s|http://security.ubuntu.com/ubuntu|http://$APT_MIRROR/ubuntu|g" \
               /etc/apt/sources.list.d/*.sources /etc/apt/sources.list 2>/dev/null || true; \
    fi; \
    ok=""; \
    for i in 1 2 3 4 5; do \
        if apt-get -o Acquire::Retries=3 update \
           && apt-get -o Acquire::Retries=3 install -y --no-install-recommends --fix-missing \
                libboost-system-dev libssl3 libmysqlclient-dev libhiredis-dev \
                ca-certificates curl; then \
            ok=1; break; \
        fi; \
        echo "apt 第 $i 轮失败,5 秒后重试" >&2; sleep 5; \
    done; \
    [ "$ok" = "1" ] || { echo "apt 连续 5 轮都失败,放弃" >&2; exit 1; }; \
    rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/imserver /usr/local/bin/imserver
COPY --from=build /src/migrations /usr/local/share/imserver/migrations
# 迁移 SQL 必须对运行用户可读:entrypoint 会以 uid 10001 跑 `--migrate`,而构建上下文里的
# 0600(本机 checkout 的 umask 会带进来)会让它直接 "cannot open migration file" ——
# fail-closed 本身是对的,但那样镜像永远起不来,所以这里和词表一样统一放开读权限。
RUN chmod -R a+rX /usr/local/share/imserver/migrations
# 聊天文字敏感词表(批次 Q):随镜像走,默认路径 /usr/local/share/imserver/data/sensitive_words.txt;
# 想换成别的文件用 IM_SENSITIVE_WORDS_FILE 指过去(改词表 = 重启容器)。
COPY --from=build /src/data /usr/local/share/imserver/data
# 词表必须对运行用户可读:容器以 uid 10001 跑,而构建上下文里的 0600(本机 checkout 的
# umask 会带进来)会让读词表直接 permission denied —— 那就成了「悄悄不拦」,比红更糟。
RUN chmod -R a+rX /usr/local/share/imserver/data
# 入口脚本:默认先 `imserver --migrate` 再起服务,迁移失败非零退出(fail-closed);
# 带参数时原样透传,`docker compose run --rm imserver --migrate` 继续可用;
# IM_SKIP_MIGRATE=1 跳过。行为与取舍见 imserver/docker-entrypoint.sh 与 docs/ops/imserver.md §1.5。
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# 必须对运行用户可执行可读:构建上下文里的 0600(本机 checkout 的 umask 会带进来)会让
# uid 10001 起不来容器 —— 与上面词表同一个坑。
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh
# M-5:非 root 运行(监听 9100/9101 都是 >1024 的端口,不需要特权)
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
USER app
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
