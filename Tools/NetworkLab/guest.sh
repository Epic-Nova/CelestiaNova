#!/bin/bash
export PATH=/usr/bin:/bin:/sbin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t tmpfs tmpfs /run
ln -s /proc/self/fd /dev/fd
ln -s /proc/self/fd/0 /dev/stdin
ln -s /proc/self/fd/1 /dev/stdout
ln -s /proc/self/fd/2 /dev/stderr
mkdir -p /dev/shm /run/secrets /run/snapshot
chmod 1777 /tmp /dev/shm
cd /nova
mkdir -p /usr/share/zoneinfo
cp UTC /usr/share/zoneinfo/UTC
mkdir -p /usr/share/postgresql/15
cp -r timezonesets /usr/share/postgresql/15/
chmod -R a+rX /usr/share/postgresql /usr/share/zoneinfo
export PGCONNECT_TIMEOUT=4
peer() { local node=$1; shift; ip netns exec "$node" "$@"; }
sql() {
    local node=$1 role=$2 db=$3
    shift 3
    local host=10.76.20.1 user="nova_dns_staging_$role"
    if [[ $role == mail ]]; then user=nova_mail_staging; fi
    if [[ $node == mlsrv* ]]; then host=10.76.10.1; fi
    PGPASSWORD=$(cat "$role") PGHOSTADDR=$host PGSSLMODE=$mode PGSSLROOTCERT=/nova/ca.pem \
      peer "$node" env LD_LIBRARY_PATH=/nova/lib /nova/bin/psql -w -XAtq -v ON_ERROR_STOP=1 \
        -h "$pgname" -p 5432 -U "$user" -d "nova_${db}_staging" -c "$1"
}
reject() {
    local reason=$1
    shift
    if "$@" >/dev/null 2>/tmp/reason; then
        echo "Unexpected acceptance on $2"
        exit 1
    fi
    grep -qi "$reason" /tmp/reason || { echo "Unexpected failure for $2 ($reason)"; exit 1; }
}
pg() {
    setpriv --reuid=65534 --regid=65534 --clear-groups env LD_LIBRARY_PATH=/nova/lib \
        /nova/bin/pg_ctl -D /nova/data -w -t 45 "$@"
}
db_start() {
    pg -l /tmp/postgres.log -o '-F' start || { tail -5 /tmp/postgres.log; exit 1; }
}
publish() {
    cp "zone$1.json" /run/snapshot/zone.json
    # ip netns exec creates a private mount namespace for the publisher.
    peer mirai bash -ec 'mount --bind /nova/writer /run/secrets/postgres-password
        exec /nova/bin/coredns catalog publish'
    cmp reader /run/secrets/postgres-password
}
query() {
    peer "$1" busybox nslookup -type=A "$2.example.test" 127.0.0.1 2>&1 || true
}
expect_answer() {
    local reply
    for _ in {1..10}; do
        reply=$(query "$1" "$2")
        if grep -Fq "$3" <<< "$reply"; then return 0; fi
        sleep 0.3
    done
    echo "$1 $2 expected $3, got $reply"
    tail -4 "/tmp/$1.dns"
    exit 1
}
portal_request() {
    peer "$1" curl -fs --max-time 4 --noproxy '*' --cacert /nova/ca.pem \
        --resolve mlsrv1.epicnova.net:443:10.77.1.1 https://mlsrv1.epicnova.net/check
}
portal_test() {
    cp portal.pem /tls/chain.pem
    cp portal.key /tls/key.pem
    cp wg0.conf /etc/wireguard/
    chmod 600 /etc/wireguard/wg0.conf
    /bin/sh /nova/tunnel mail >/tmp/portal.log 2>&1 &
    for _ in {1..30}; do
        if ip -4 addr show wg0 2>/dev/null | grep -q '10.77.1.1/29'; then break; fi
        sleep 0.2
    done
    wg show wg0 >/dev/null
    nft list table inet celestia_mail >/dev/null
    # HTTP test fixture behind the real Stalwart reverse proxy.
    mkdir /www
    echo private >/www/check
    busybox httpd -p 127.0.0.1:8080 -h /www
    nginx -c /nova/nginx.conf
    for device in alice carol; do
        local id=2
        if [[ $device == carol ]]; then id=3; fi
        local ip="192.0.2.2$id"
        ip netns add "$device"
        ip link add "p$id" type veth peer name eth0 netns "$device"
        ip link set "p$id" up
        ip route add "$ip/32" dev "p$id" src 192.0.2.1
        peer "$device" ip link set lo up
        peer "$device" ip link set eth0 up
        peer "$device" ip addr add "$ip/32" dev eth0
        peer "$device" ip route add default dev eth0
        if portal_request "$device" >/dev/null; then exit 1; fi
        peer "$device" ip link add client type wireguard
        peer "$device" ip addr add "10.77.1.$id/29" dev client
        peer "$device" wg set client private-key "/nova/keyforge_wireguard-$device" \
            peer "$(cat portal.pub)" endpoint 192.0.2.1:51820 allowed-ips 10.77.1.1/32
        peer "$device" ip link set client up
        [[ $(portal_request "$device") == private ]]
    done
    wg set wg0 peer "$(cat alice.pub)" remove
    if portal_request alice >/dev/null; then exit 1; fi
    [[ $(portal_request carol) == private ]]
    echo "HTTPS portal verified with two peers, removal blocks only the selected peer"
}
run_lab() {
    set -Eeuo pipefail
    trap 'echo "Failed at guest line $LINENO"' ERR
    modprobe wireguard
    modprobe veth
    modprobe nf_tables
    ip link set lo up
    ip addr add 192.0.2.1/32 dev lo
    nft -f database.nft
    bash check-service-vpn-firewall nova_pg
    for kind in dns mail; do
        wg-quick up "/nova/wg-db-$kind.conf" >/tmp/wglog 2>&1
    done
    i=10
    for node in mirai east mlsrv1 mlsrv2; do
        i=$((i+1))
        ip netns add "$node"
        ip link add "v$i" type veth peer name eth0 netns "$node"
        ip link set "v$i" up
        ip route add "192.0.2.$i/32" dev "v$i" src 192.0.2.1
        peer "$node" ip link set lo up
        peer "$node" ip link set eth0 up
        peer "$node" ip addr add "192.0.2.$i/32" dev eth0
        peer "$node" ip route add 192.0.2.1/32 dev eth0
        kind=dns
        if [[ $node == mlsrv* ]]; then kind=mail; fi
        mkdir "$node"
        cp "$node.wg-db-$kind.conf" "$node/wg-db-$kind.conf"
        peer "$node" wg-quick up "/nova/$node/wg-db-$kind.conf" >/tmp/wglog 2>&1
    done
    echo "Four isolated WireGuard peers ready"
    chmod 755 /nova bin lib
    chmod -R a+rX bin lib
    chmod 644 server.pem
    chown -R 65534:65534 data server.key
    chmod 700 data
    chmod 600 server.key
    grep -q "^nobody:" /etc/passwd || echo "nobody:x:65534:65534:nobody:/tmp:/bin/sh" >>/etc/passwd
    db_start
    for db in dns mail; do
        LD_LIBRARY_PATH=/nova/lib bin/psql -Xq -v ON_ERROR_STOP=1 -U postgres -h /tmp -d postgres -f "$db.sql"
    done
    pgname=pg.staging.epicnova.net
    mode=verify-full
    probe="select host(inet_client_addr()) from pg_stat_ssl where pid=pg_backend_pid() and ssl"
    [[ $(sql mirai writer dns "$probe") == 10.76.20.2 ]]
    [[ $(sql east reader dns "$probe") == 10.76.20.3 ]]
    [[ $(sql mlsrv1 mail mail "$probe") == 10.76.10.2 ]]
    [[ $(sql mlsrv2 mail mail "$probe") == 10.76.10.3 ]]
    echo "PostgreSQL verified TLS on all four actual tunnel addresses"
    for role in reader writer; do
        reject 'pg_hba' sql mlsrv1 "$role" dns "$probe"
    done
    reject 'pg_hba' sql mirai mail mail "$probe"
    reject 'pg_hba' sql east writer dns "$probe"
    reject 'permission denied' sql east reader dns 'update dns.catalog set revision=1'
    mode=disable
    reject 'pg_hba' sql mirai reader dns "$probe"
    mode=verify-full
    pgname=wrong.example.test
    reject 'does not match' sql east reader dns "$probe"
    pgname=pg.staging.epicnova.net
    echo "Cross-service, replica writer, reader UPDATE, plaintext and wrong hostname denied"
    sql mlsrv1 mail mail "CREATE TABLE lab(id int); INSERT INTO lab VALUES (17)"
    [[ $(sql mlsrv2 mail mail 'SELECT id FROM lab') == 17 ]]
    echo "Mail database visible to both mail peers"
    cp ca.pem /run/secrets/postgres-ca.pem
    cp postgres.json redis-password /run/secrets/
    cp reader /run/secrets/postgres-password
    publish 1
    cat >/tmp/Corefile <<'EOF'
example.test:53 {
    bind 127.0.0.1
    redis_cache {
        endpoint 127.0.0.1:6379
        key_prefix nova-staging:example.test-r1
        success 120s
        denial 10s
        password {$CELESTIA_DNS_REDIS_PASSWORD}
        timeout {
            read 50ms
        }
    }
    nova_postgres example.test
}
EOF
    for node in mirai east; do
        ip netns exec "$node" env LD_LIBRARY_PATH=/nova/lib /nova/bin/redis-server redis.conf >/tmp/"$node".redis 2>&1 &
        if [[ $node == east ]]; then cachepid=$!; fi
        peer "$node" /nova/bin/coredns -conf /tmp/Corefile >/tmp/"$node".dns 2>&1 &
    done
    sleep 2
    for node in mirai east; do expect_answer "$node" mail 192.0.2.1; done
    publish 2
    kill "$cachepid"
    wait "$cachepid" || true
    if peer east busybox nc -w 1 127.0.0.1 6379 </dev/null 2>/dev/null; then exit 1; fi
    expect_answer east fresh 192.0.2.2
    expect_answer mirai fresh 192.0.2.2
    echo "Both CoreDNS listeners read revision 2 on misses, including without Redis"
    sleep 1
    pg -m fast stop
    expect_answer mirai fresh 192.0.2.2
    expect_answer east fresh SERVFAIL
    expect_answer mirai unknown SERVFAIL
    db_start
    expect_answer east fresh 192.0.2.2
    echo "Cached answer, fail-closed misses and database recovery verified"
    nft flush chain inet nova_pg forward
    if bash check-service-vpn-firewall nova_pg 2>/dev/null; then exit 1; fi
    echo "Incomplete firewall rejected"
    portal_test
    echo "LAB PASSED"
}
(run_lab)
busybox poweroff -f
