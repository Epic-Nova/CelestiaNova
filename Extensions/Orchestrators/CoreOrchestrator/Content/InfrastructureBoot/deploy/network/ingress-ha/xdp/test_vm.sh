#!/bin/bash
# Test only the disposable guest's dummy0. No host attach, NIC, KVM or root required.
set -euo pipefail
cd "$(dirname "$0")"
if (( $# != 2 )); then
    echo "Usage: bash test_vm.sh /boot/vmlinuz-VERSION /lib/modules/VERSION/kernel/drivers/net/dummy.ko.xz" >&2
    exit 2
fi
kernel=$(realpath "$1")
dummy=$(realpath "$2")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
guest=$work/guest
mkdir -p "$guest"/{bin,dev,etc,lib,lib64,tmp,proc,sys}
cp director.bpf.o nova-xdp test-director "$guest"
cp "$(command -v busybox)" "$guest/bin/"
ldd ./test-director | awk '/=> \// {print $3}' | while read -r lib; do
    cp -L "$lib" "$guest/lib/"
done
cp -L /lib64/ld-linux-x86-64.so.2 "$guest/lib64/"
xz -dc "$dummy" > "$guest/dummy.ko"

cat > "$guest/init" <<'GUEST'
#!/bin/busybox sh
set -e
export PATH=/bin
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
ulimit -l unlimited
./test-director ./director.bpf.o
insmod dummy.ko
ip link set dummy0 up
ip addr add 203.0.113.10/32 dev dummy0
mkfifo /in
exec 3<>/in
set -- --attach dummy0 203.0.113.10 02:00:00:00:00:02
./nova-xdp "$@" 0<&3 &
pid=$!
echo "$(cut -d. -f1 /proc/uptime)000000000 100 100" >&3
sleep 1
# A second exclusive link must fail without affecting the first one.
if ./nova-xdp "$@" </dev/null 2>/second; then exit 1; fi
if grep -q 'nova-xdp attached' /second; then exit 1; fi
kill -TERM "$pid"
wait "$pid"
# The controller must be detachable and reject a stale sample on reattach.
if echo '0 100 100' | ./nova-xdp "$@" 2>/stale; then exit 1; fi
grep -q 'nova-xdp attached' /stale
grep -q 'nova-xdp draining' /stale
echo 'PASS isolated XDP attach, exclusive link, SIGTERM detach and stale input'
poweroff -f
GUEST
chmod +x "$guest/init"
(cd "$guest" && find . -print0 | cpio --null -o -H newc 2>/dev/null | gzip -1) > "$work/initrd.gz"
QEMU_BIOS_PATH=${QEMU_BIOS_PATH:-}
QEMU_DATA_PATH=${QEMU_DATA_PATH:-}
qemu=()
if [[ -n "$QEMU_BIOS_PATH" ]]; then qemu+=(-bios "$QEMU_BIOS_PATH"); fi
if [[ -n "$QEMU_DATA_PATH" ]]; then qemu+=(-L "$QEMU_DATA_PATH"); fi
timeout 150s qemu-system-x86_64 -accel tcg -m 384M -smp 1 -nodefaults -display none \
    -serial stdio -monitor none -nic none -no-reboot "${qemu[@]}" \
    -kernel "$kernel" -initrd "$work/initrd.gz" \
    -append 'console=ttyS0 rdinit=/init panic=-1 quiet loglevel=4' | tee "$work/output"
grep -q '^PASS Linux XDP' "$work/output"
grep -q '^PASS isolated XDP' "$work/output"
