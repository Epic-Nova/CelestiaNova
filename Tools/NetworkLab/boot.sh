#!/bin/bash
set -euo pipefail
mkdir -p /lab/{bin,sbin,usr/bin,etc/wireguard,root,sys,dev,proc,run,tmp,lib,usr/share,lib64,tls,var/log/nginx,var/lib/nginx,var/cache/nginx}
cp -a /lib/modules /lab/lib/
cp /lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 /lab/lib64/
cp /etc/{passwd,group,nsswitch.conf,hosts} /lab/etc/
cp /bin/busybox /bin/bash /lab/bin/
ln -s bash /lab/bin/sh
for app in mount umount cut cat seq tr sed wc date grep sleep head tail awk chown chmod mkdir stat readlink dirname basename sort rm mktemp cp uname sysctl find xargs killall timeout env touch printf test expr ls ln cmp mv nslookup; do
    ln -sf /bin/busybox "/lab/bin/$app"
done
cp /usr/bin/{wg,wg-quick,curl,readlink,setpriv} /lab/usr/bin
cp /sbin/{ip,nft,nginx} /lab/sbin/
cp /usr/bin/kmod /lab/bin/
ln -s /bin/kmod /lab/sbin/modprobe
for file in /usr/bin/setpriv /bin/bash /usr/bin/{wg,curl,readlink,kmod} /sbin/{ip,nft,nginx}; do
    ldd "$file" |awk '$3~/^\//{print $3}'
done | sort -u | xargs -r cp -L --parents -t /lab/
cp /test/guest.sh /lab/init
chmod +x /lab/init
cp -a /data /lab/nova
cd /lab
find . -print0 | cpio --null -o -H newc > /ram/ramfs
exec timeout 360 qemu-system-x86_64 -m 2200 -smp 3 -accel tcg -cpu max -no-reboot -nographic -nic none \
  -kernel /boot/vmlinuz-* -initrd /ram/ramfs -append 'console=ttyS0 quiet panic=-1 rdinit=/init random.trust_cpu=on'
