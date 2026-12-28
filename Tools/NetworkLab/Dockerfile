FROM debian:trixie-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends qemu-system-x86 linux-image-cloud-amd64 busybox-static kmod cpio iproute2 wireguard-tools curl nftables nginx-light procps gzip && apt-get clean
