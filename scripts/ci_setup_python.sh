#!/bin/bash
# CI 内网适配：下载并解压 python-build-standalone（预编译 cpython），供各 job 使用。
# 用法: bash scripts/ci_setup_python.sh <3.12|3.15>   （当前支持 3.12.16 / 3.15.3）
# 依赖: 容器内已配置 HTTP(S)_PROXY（runner config.yaml 已注入）；curl + python3（镜像自带 3.14）
set -euo pipefail

VER="$1"
# Intranet: act-runner does NOT propagate workflow-level env: into the job
# container's step environment (verified: the curl below got rc=35 without an
# explicit export, while the same download succeeds with the proxy set). Export
# the office proxy here so every outbound fetch in this script is covered.
export HTTP_PROXY="${HTTP_PROXY:-http://10.20.98.49:7890}"
export HTTPS_PROXY="${HTTPS_PROXY:-http://10.20.98.49:7890}"
export NO_PROXY="${NO_PROXY:-gitea,localhost,127.0.0.1,192.168.100.121}"
# curl 8.x in the runner image ignores the uppercase HTTPS_PROXY for https URLs
# (verified: uppercase -> connect timeout, lowercase https_proxy -> works); export
# both cases so curl, wget and pip all pick up the office proxy.
export http_proxy="${http_proxy:-$HTTP_PROXY}"
export https_proxy="${https_proxy:-$HTTPS_PROXY}"
export no_proxy="${no_proxy:-$NO_PROXY}"
# npmmirror 镜像了 astral/python-build-standalone 的全部 releases（github 在本内网不可达）
# npmmirror 302 跳到 CDN 在本内网代理下不稳定，直接下载 CDN 直连地址（实测 ~10MB/s）
CDN="https://cdn.npmmirror.com/binaries/python-build-standalone/20261215"
BASE="$CDN"

case "$VER" in
  3.12) PYVER="3.12.16";;
  3.15) PYVER="3.15.3";;
  *) echo "不支持版本: $VER (仅 3.12 / 3.15)" >&2; exit 2;;
esac

PREFIX="/opt/cpython-$PYVER"
if [ -x "$PREFIX/python/bin/python3" ]; then
  echo "python $PYVER 已安装: $PREFIX"
else
  TARBALL="/tmp/cpython-$PYVER.tar.gz"
  URL="$BASE/cpython-${PYVER}%2B20261215-x86_64-unknown-linux-gnu-install_only.tar.gz"
  echo "下载 $URL"
  # 长超时 + 强重试：CDN 大文件经内网代理偶发连接超时（本地实测 60MB 稳定，
  # 但 CI job 容器里曾 10s connect-timeout 连续失败）；放宽超时与重试即可覆盖。
  curl -fsSL --connect-timeout 30 --max-time 300 --retry 8 --retry-all-errors \
       --retry-delay 5 -o "$TARBALL" "$URL"
  echo "解压 $TARBALL -> $PREFIX"
  mkdir -p "$PREFIX"
  python3 -c "import tarfile; tarfile.open('$TARBALL','r:gz').extractall('$PREFIX', filter='data')"
  rm -f "$TARBALL"
fi

# 输出给 GITHUB_PATH（若在 Actions 环境），否则直接导出到当前 shell
PYBIN="$PREFIX/python/bin"
if [ -n "${GITHUB_PATH:-}" ]; then
  echo "$PYBIN" >> "$GITHUB_PATH"
else
  export PATH="$PYBIN:$PATH"
fi
echo "python -> $PYBIN/python3"
"$PYBIN/python3" -V
