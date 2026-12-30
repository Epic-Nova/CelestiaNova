// SPDX-License-Identifier: GPL-2.0
/* Optional single-arm DSR between two HAProxy nodes sharing one service VIP. */
#include <linux/bpf.h>
#include <linux/if_ether.h>
#include <linux/ip.h>
#include <linux/in.h>
#include <linux/tcp.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_endian.h>
#include "director.h"

/* Hash replacement publishes the entire immutable configuration atomically. */
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct weights);
} policy SEC(".maps");

/* Do not evict an active TCP conversation to admit a new one. */
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, MAX_FLOWS);
    __type(key, struct flow_key);
    __type(value, struct binding);
} flows SEC(".maps");

static __always_inline int equal_mac(const __u8 *a, const __u8 *b)
{
    return a[0] == b[0] && a[1] == b[1] && a[2] == b[2] &&
           a[3] == b[3] && a[4] == b[4] && a[5] == b[5];
}

SEC("xdp")
int nova_director(struct xdp_md *ctx)
{
    void *end = (void *)(long)ctx->data_end;
    struct ethhdr *eth = (void *)(long)ctx->data;
    if ((void *)(eth + 1) > end || eth->h_proto != bpf_htons(ETH_P_IP))
        return XDP_PASS;
    struct iphdr *ip = (void *)(eth + 1);
    if ((void *)(ip + 1) > end || ip->version != 4 || ip->ihl != 5 ||
        ip->protocol != IPPROTO_TCP || (ip->frag_off & bpf_htons(0x3fff)))
        return XDP_PASS;
    struct tcphdr *tcp = (void *)(ip + 1);
    if ((void *)(tcp + 1) > end || tcp->dest != bpf_htons(443) ||
        tcp->doff < 5 || bpf_ntohs(ip->tot_len) < sizeof(*ip) + tcp->doff * 4 ||
        bpf_ntohs(ip->tot_len) > (__u64)(end - (void *)ip))
        return XDP_PASS;

    __u32 zero = 0;
    struct weights *w = bpf_map_lookup_elem(&policy, &zero);
    if (!w || ip->daddr != w->vip || !equal_mac(eth->h_dest, w->own_mac) ||
        equal_mac(eth->h_source, w->peer_mac))
        return XDP_PASS; /* The peer must terminate redirected packets directly. */

    struct flow_key key = { .client = ip->saddr, .port = tcp->source };
    __u64 now = bpf_ktime_get_ns();
    struct binding *b = bpf_map_lookup_elem(&flows, &key);
    if (!b) {
        /* Leave established sessions that predate this director on the host. */
        if (!tcp->syn || tcp->ack || tcp->rst || tcp->fin)
            return XDP_PASS;
        __u32 total = (__u32)w->local + w->peer;
        struct binding initial = {
            .seen = now,
            .peer = w->expires > now && w->peer && total &&
                    (bpf_get_prandom_u32() % total) >= w->local,
        };
        /* Retransmits arriving on another CPU must honor the first binding. */
        bpf_map_update_elem(&flows, &key, &initial, BPF_NOEXIST);
        b = bpf_map_lookup_elem(&flows, &key);
        if (!b)
            return XDP_PASS; /* Full map, local HAProxy handles the new flow. */
    }
    b->seen = now;
    if (!b->peer)
        return XDP_PASS;
    /* Only the two Ethernet addresses change. TCP, IP and TLS remain intact. */
    __builtin_memcpy(eth->h_source, w->own_mac, ETH_ALEN);
    __builtin_memcpy(eth->h_dest, w->peer_mac, ETH_ALEN);
    return XDP_TX;
}

char LICENSE[] SEC("license") = "GPL";
