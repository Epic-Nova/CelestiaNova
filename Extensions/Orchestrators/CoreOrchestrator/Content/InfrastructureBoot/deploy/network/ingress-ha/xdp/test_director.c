/* Exercise the compiled XDP program through BPF_PROG_TEST_RUN. Never attach it here. */
#include <arpa/inet.h>
#undef NDEBUG
#include <assert.h>
#include <linux/if_ether.h>
#include <linux/ip.h>
#include <linux/tcp.h>
#include <stdio.h>
#include <string.h>
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include "director.h"

struct packet {
    struct ethhdr eth;
    struct iphdr ip;
    struct tcphdr tcp;
    __u8 data[32];
} __attribute__((packed));

static struct weights w = {
    .expires = ~0ULL, .peer = 1, .local = 0,
    .own_mac = {2, 0, 0, 0, 0, 1}, .peer_mac = {2, 0, 0, 0, 0, 2}
};

static void check(int fd, struct packet in, __u32 size, __u32 result)
{
    struct packet out = {0};
    struct bpf_test_run_opts opts = {
        .sz = sizeof(opts), .data_in = &in, .data_size_in = size,
        .data_out = &out, .data_size_out = sizeof(out), .repeat = 1
    };
    assert(!bpf_prog_test_run_opts(fd, &opts));
    assert(opts.retval == result && opts.data_size_out == size);
    if (result == XDP_TX) {
        memcpy(in.eth.h_dest, w.peer_mac, 6);
        memcpy(in.eth.h_source, w.own_mac, 6);
    }
    assert(!memcmp(&in, &out, size));
}

static void publish(int fd)
{
    __u32 key = 0;
    assert(!bpf_map_update_elem(fd, &key, &w, BPF_ANY));
}

#define PASS(changed) do { struct packet other = p; changed; check(fd, other, sizeof(other), XDP_PASS); } while (0)

int main(int argc, char **argv)
{
    assert(argc == 2);
    struct bpf_object *obj = bpf_object__open_file(argv[1], NULL);
    assert(obj && !bpf_object__load(obj));
    int fd = bpf_program__fd(bpf_object__find_program_by_name(obj, "nova_director"));
    int map = bpf_object__find_map_fd_by_name(obj, "policy");
    assert(fd >= 0 && map >= 0);
    w.vip = inet_addr("203.0.113.10");
    struct packet p = {
        .eth.h_proto = htons(ETH_P_IP),
        .ip = { .version = 4, .ihl = 5, .protocol = IPPROTO_TCP,
                .saddr = inet_addr("192.0.2.50"), .daddr = w.vip,
                .tot_len = htons(sizeof(p) - sizeof(struct ethhdr)) },
        .tcp = { .dest = htons(443), .source = htons(12501), .doff = 5, .syn = 1 },
        .data = { 0x16, 0x03, 0x03, 1, 2, 3 }
    };
    memcpy(p.eth.h_dest, w.own_mac, 6);
    /* Unconfigured, truncated, unusual protocols and non-target destinations. */
    check(fd, p, sizeof(p), XDP_PASS);
    publish(map);
    check(fd, p, 16, XDP_PASS);
    check(fd, p, 48, XDP_PASS);
    check(fd, p, sizeof(p) - 1, XDP_PASS);
    PASS(other.eth.h_proto = htons(ETH_P_IPV6));
    PASS(other.eth.h_proto = htons(ETH_P_8021Q));
    PASS(other.ip.frag_off = htons(0x2000));
    PASS(other.ip.frag_off = htons(1));
    PASS(other.ip.ihl = 6);
    PASS(other.ip.protocol = IPPROTO_UDP);
    PASS(other.ip.daddr = inet_addr("192.0.2.11"));
    PASS(other.tcp.doff = 3);
    PASS(other.tcp.dest = htons(80));
    PASS(other.eth.h_dest[5]++);
    PASS(memcpy(other.eth.h_source, w.peer_mac, 6));
    PASS(other.tcp.syn = 0; other.tcp.ack = 1);
    PASS(other.tcp.ack = 1);
    PASS(other.tcp.rst = 1);
    PASS(other.tcp.fin = 1);
    /* Same flow remains on the original peer during drain and stale samples. */
    check(fd, p, sizeof(p), XDP_TX);
    w.peer = 0;
    w.local = 1;
    publish(map);
    check(fd, p, sizeof(p), XDP_TX);
    PASS(other.tcp.source = htons(12502));
    p.tcp.syn = 0;
    p.tcp.ack = 1;
    check(fd, p, sizeof(p), XDP_TX);
    w.peer = 1;
    w.local = 0;
    w.expires = 0;
    publish(map);
    check(fd, p, sizeof(p), XDP_TX);
    PASS(other.tcp.source = htons(12502));
    p.tcp.syn = 1;
    p.tcp.ack = 0;
    PASS(other.tcp.source = htons(12503));
    /* A local choice stays local when the weights change. */
    w.expires = ~0ULL;
    publish(map);
    PASS(other.tcp.source = htons(12502));
    PASS(other.tcp.source = htons(12503));
    w.local = 1;
    w.peer = 1;
    publish(map);
    int local = 0, peer = 0;
    for (int i = 0; i < 128; i++) {
        p.tcp.source = htons(20000 + i);
        struct packet out;
        struct bpf_test_run_opts opts = {
            .sz = sizeof(opts), .data_in = &p, .data_size_in = sizeof(p),
            .data_out = &out, .data_size_out = sizeof(out), .repeat = 1
        };
        assert(!bpf_prog_test_run_opts(fd, &opts));
        assert(opts.retval == XDP_TX || opts.retval == XDP_PASS);
        if (opts.retval == XDP_TX)
            peer++;
        else
            local++;
        check(fd, p, sizeof(p), opts.retval);
        w.local = 0;
        publish(map);
        check(fd, p, sizeof(p), opts.retval);
        w.local = 1;
        publish(map);
    }
    assert(local && peer);
    bpf_object__close(obj);
    printf("PASS Linux XDP, policy, fallback, drain, TCP affinity, exact frame, local=%d peer=%d\n", local, peer);
    return 0;
}
