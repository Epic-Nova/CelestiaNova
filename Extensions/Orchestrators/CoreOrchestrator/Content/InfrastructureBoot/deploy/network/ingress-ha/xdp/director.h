#ifndef NOVA_XDP_DIRECTOR_H
#define NOVA_XDP_DIRECTOR_H

#include <linux/types.h>

/* One interface, one dedicated IPv4 VIP and port 443 per map. */
#define MAX_FLOWS 262144
#define NS 1000000000ULL
#define IDLE_NS (180 * NS)
#define HEALTH_NS (6 * NS)

struct weights {
    __u64 expires;
    __be32 vip;
    __u16 local, peer;
    __u8 own_mac[6], peer_mac[6];
};

struct flow_key {
    __be32 client;
    __be16 port;
    __u16 pad;
};

struct binding {
    __u64 seen;
    __u32 peer;
    __u32 pad;
};
#endif
