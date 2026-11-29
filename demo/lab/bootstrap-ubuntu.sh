#!/usr/bin/env bash
# Recreate the single-host OpenTenBase V5.21 teaching cluster in a fresh VM.
set -euo pipefail
source /etc/os-release
base=/opt/otb-course
account=opentenbase
commit=b2b129b35b58855ea0017650ab2abce192a4d93c
if [[ $ID != ubuntu || $VERSION_ID != 22.04 || $(uname -m) != aarch64 ]]; then
    echo "此实验配方已验证 Ubuntu 22.04 ARM64，请在相同版本的专用虚拟机内运行。" >&2
    exit 2
fi
if [[ $EUID == 0 || -e $base ]] || id "$account" >/dev/null 2>&1; then
    echo "需要可 sudo 的普通用户、空闲的 /opt/otb-course 路径和未使用的 opentenbase 账户。" >&2
    exit 2
fi
sudo -v
sudo install -d -o "$(id -un)" -g "$(id -gn)" "$base" "$base/build"
cd "$base/build"
export DEBIAN_FRONTEND=noninteractive
packages=(build-essential bison flex curl ca-certificates openssh-server sshpass
          libreadline-dev zlib1g-dev libssl-dev libossp-uuid-dev libssh2-1-dev
          libcurl4-openssl-dev liblz4-dev libzstd-dev locales python3-venv)
missing=()
for package in "${packages[@]}"; do
    if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null) != "install ok installed" ]]; then
        missing+=("$package")
    fi
done
if (( ${#missing[@]} )); then
    sudo apt-get -o Acquire::Retries=2 update -qq
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${missing[@]}"
fi
sudo systemctl start ssh
sudo localedef -i zh_CN -f UTF-8 zh_CN.UTF-8

fetch() {
    local name=$1 url=$2 digest=$3
    if [[ -n ${OTB_LAB_CACHE:-} && -f "$OTB_LAB_CACHE/$name" ]]; then
        cp "$OTB_LAB_CACHE/$name" "$name"
    else
        curl -fLsS --retry 2 "$url" -o "$name"
    fi
    echo "$digest  $name" | sha256sum --check -
}
fetch community.tgz "https://codeload.github.com/OpenTenBase/OpenTenBase/tar.gz/$commit" \
    4a594b253c1cdf15f5b0c19d68ef7fdb89dba957ef945707b5b6f1dc241f6ca1
fetch xml.tar.xz https://download.gnome.org/sources/libxml2/2.9/libxml2-2.9.14.tar.xz \
    60d74a257d1ccec0475e749cba2f21559e48139efba6ff28224357c7c798dfee
tar xf xml.tar.xz
jobs=${OTB_BUILD_JOBS:-4}
(
    cd libxml2-2.9.14
    ./configure --prefix="$base/xml" --without-icu --without-python --without-lzma
    make -s -j"$jobs"
    make -s install
) > xml-build.log 2>&1

mkdir source
tar xzf community.tgz --strip-components=1 -C source
export XML2_CONFIG="$base/xml/bin/xml2-config" LD_LIBRARY_PATH="$base/xml/lib"
export LDFLAGS="-Wl,-rpath,$base/xml/lib"
(
    cd source
    # This commit hard-codes /usr/local/lib in its generated configure script.
    # Resolve only the two archive paths against the VM's distro packages.
    for lib in zstd lz4; do
        archive=$(cc -print-file-name="lib$lib.a")
        test -f "$archive"
        sed -i "s|/usr/local/lib/lib$lib.a|$archive|g" configure
    done
    ./configure --prefix="$base/native" --enable-user-switch --with-libxml \
        --disable-license --with-openssl --with-ossp-uuid CFLAGS="-O1 -g0 -fcommon"
    make -s -j"$jobs"
    make -s install
    for extension in pageinspect opentenbase_ctl; do
        make -s -j"$jobs" -C "contrib/$extension"
        make -s -C "contrib/$extension" install
    done
) > native-build.log 2>&1

sudo useradd -m -s /bin/bash "$account"
run_as_db=(sudo -H -u "$account")
sudo install -d -o "$account" -g "$account" "$base/instance"
cd "$base/instance"
"${run_as_db[@]}" tar czf opentenbase-5.21-i.aarch64.tar.gz -C "$base/native" .
"${run_as_db[@]}" bash -e <<'SETUP_SSH'
umask 077
mkdir -p ~/.ssh
ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
printf 'from="127.0.0.1",restrict %s\n' "$(cat ~/.ssh/id_ed25519.pub)" > ~/.ssh/authorized_keys
printf '127.0.0.1 %s\n' "$(cat /etc/ssh/ssh_host_ed25519_key.pub)" > ~/.ssh/known_hosts
ssh -o BatchMode=yes 127.0.0.1 true
SETUP_SSH
"${run_as_db[@]}" tee postgres.conf >/dev/null <<'CONF'
shared_buffers = 48MB
fn_shared_buffers = 16MB
max_connections = 80
max_pool_size = 80
max_wal_size = 256MB
min_wal_size = 32MB
wal_keep_segments = 8
log_filename = 'postgresql-%Y-%m-%d_%H%M%S.log'
CONF
"${run_as_db[@]}" tee cluster.ini >/dev/null <<INI
[instance]
name=course_lab
type=distributed
package=$base/instance/opentenbase-5.21-i.aarch64.tar.gz
[gtm]
master=127.0.0.1
[coordinators]
master=127.0.0.1
nodes-per-server=1
conf=$base/instance/postgres.conf
[datanodes]
master=127.0.0.1
nodes-per-server=2
conf=$base/instance/postgres.conf
[server]
ssh-user=$account
ssh-password=
ssh-port=22
[log]
level=INFO
INI
ctl="$base/native/bin/opentenbase_ctl"
"${run_as_db[@]}" "$ctl" install -c "$PWD/cluster.ini"
state=$("${run_as_db[@]}" "$ctl" status -c "$PWD/cluster.ini")
if ! grep -Fq '[Result] Total: 4, Running: 4, Stopped: 0, Unknown: 0' <<< "$state"; then
    "${run_as_db[@]}" "$ctl" start -c "$PWD/cluster.ini"
    state=$("${run_as_db[@]}" "$ctl" status -c "$PWD/cluster.ini")
fi
printf '%s\n' "$state"
grep -Fq '[Result] Total: 4, Running: 4, Stopped: 0, Unknown: 0' <<< "$state"
port=$(sed -nE 's/^PSQL connection: psql -h 127\.0\.0\.1 -p ([0-9]+) .*/\1/p' <<< "$state")
[[ "$port" =~ ^[0-9]+$ ]]
"${run_as_db[@]}" tee env.sh >/dev/null <<ENV
export PGHOST=127.0.0.1 PGPORT=$port PGUSER=$account
export OTB_CTL_CONFIG=$PWD/cluster.ini
export OTB_PSQL=$base/native/bin/psql OTB_CTL=$ctl
export OTB_LOG_FILE=/home/$account/run/instance/course_lab/cn0001/data/pg_ctl_start.log
export OTB_TIMEOUT=150
ENV
# The community controller writes SQL ports into pgxc_node, but this revision
# omits the forward ports used to return distributed aggregate results.
psql=("${run_as_db[@]}" "$base/native/bin/psql" -XwqAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$account" -d postgres)
nodes=$("${psql[@]}" -p "$port" -c "SELECT node_name, node_port FROM pg_catalog.pgxc_node
    WHERE node_type IN ('C','D') AND node_host='127.0.0.1' ORDER BY node_name")
ports=()
alter=''
while IFS='|' read -r name sqlport; do
    [[ $name =~ ^(cn|dn)[0-9]+$ && $sqlport =~ ^[0-9]+$ ]]
    endpoint=$("${psql[@]}" -p "$sqlport" -c "SELECT current_setting('pgxc_node_name'), current_setting('forward_port')")
    IFS='|' read -r localname forward <<< "$endpoint"
    if [[ $localname != "$name" || ! $forward =~ ^[0-9]+$ || $forward -lt 1 || $forward -gt 65535 ]]; then
        echo "无法核对 $name 的实际转发端口，收到 $endpoint" >&2
        exit 1
    fi
    ports+=("$sqlport")
    alter+="ALTER NODE \"$name\" WITH (HOST='127.0.0.1', PORT=$sqlport, FORWARD=$forward); "
done <<< "$nodes"
[[ ${#ports[@]} -eq 3 ]]
for sqlport in "${ports[@]}"; do
    "${psql[@]}" -p "$sqlport" -c "$alter"
    "${psql[@]}" -p "$sqlport" -c 'SELECT pgxc_pool_reload()'
done
"${psql[@]}" -p "$port" -c 'SELECT node_name, node_type, node_port, node_forward_port FROM pg_catalog.pgxc_node ORDER BY node_name'
echo "集群就绪。切换到 opentenbase 后执行 source $PWD/env.sh。"
