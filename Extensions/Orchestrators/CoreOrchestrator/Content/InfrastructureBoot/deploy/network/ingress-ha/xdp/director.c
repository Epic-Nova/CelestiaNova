/* Foreground Linux controller. Closing the non-pinned BPF link removes only our program. */
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <ifaddrs.h>
#include <linux/if_ether.h>
#include <net/if.h>
#include <net/if_arp.h>
#include <netpacket/packet.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include "director.h"

/* Do not open an operator-supplied program from a privileged process. */
static const unsigned char bytecode[] = {
#include "director_blob.h"
};
static volatile sig_atomic_t draining, immediate;

static void stop(int sig)
{
    draining = 1;
    if (sig == SIGINT)
        immediate = 1;
}

static __u64 now_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts))
        abort();
    return ts.tv_sec * NS + ts.tv_nsec;
}

static int interface(const char *dev, const char *vip, const char *peer, struct weights *w)
{
    struct ifaddrs *list;
    unsigned int idx = if_nametoindex(dev);
    int assigned = 0, ethernet = 0;
    if (strlen(peer) != 17)
        return 0;
    for (int i = 0; i < 17; i++)
        if (i % 3 == 2 ? peer[i] != ':' : !isxdigit((unsigned char)peer[i]))
            return 0;
    if (!idx || inet_pton(AF_INET, vip, &w->vip) != 1 || !w->vip ||
        ntohl(w->vip) >= 0xe0000000U ||
        sscanf(peer, "%2hhx:%2hhx:%2hhx:%2hhx:%2hhx:%2hhx",
               &w->peer_mac[0], &w->peer_mac[1], &w->peer_mac[2],
               &w->peer_mac[3], &w->peer_mac[4], &w->peer_mac[5]) != 6 ||
        w->peer_mac[0] & 1 || !memcmp(w->peer_mac, (unsigned char[6]){0}, 6))
        return 0;
    if (getifaddrs(&list))
        return 0;
    for (struct ifaddrs *a = list; a; a = a->ifa_next) {
        if (!a->ifa_addr || !(a->ifa_flags & IFF_UP))
            continue;
        if (a->ifa_addr->sa_family == AF_INET &&
            ((struct sockaddr_in *)a->ifa_addr)->sin_addr.s_addr == w->vip)
            assigned = 1;
        if (a->ifa_addr->sa_family == AF_PACKET && !strcmp(a->ifa_name, dev)) {
            struct sockaddr_ll *mac = (void *)a->ifa_addr;
            if (mac->sll_hatype == ARPHRD_ETHER && mac->sll_halen == ETH_ALEN) {
                memcpy(w->own_mac, mac->sll_addr, ETH_ALEN);
                ethernet = 1;
            }
        }
    }
    freeifaddrs(list);
    return assigned && ethernet && memcmp(w->own_mac, w->peer_mac, ETH_ALEN) ? (int)idx : 0;
}

/* The probe may choose relative weights only. The VIP and peer MAC stay fixed. */
static int sample(char *line, struct weights *w)
{
    __u64 input[3];
    for (int i = 0; i < 3; i++) {
        char *end;
        errno = 0;
        input[i] = strtoull(line, &end, 10);
        if (errno || *line < '0' || *line > '9' || *end != (i == 2 ? '\0' : ' '))
            return -1;
        line = end + 1;
    }
    __u64 now = now_ns();
    if (!input[0] || input[0] > now || now - input[0] >= HEALTH_NS || input[1] > 1000 || input[2] > 1000)
        return -1;
    w->local = input[1];
    w->peer = input[2];
    w->expires = input[0] + HEALTH_NS;
    return 0;
}

/* Sweep a bounded number of slots per tick. No active flow is displaced by SYNs. */
static int collect(int fd, bool restart)
{
    enum { BATCH = 4096 };
    static struct binding bindings[BATCH];
    static struct flow_key keys[BATCH];
    static __u32 cursor;
    static bool ongoing, has_peer;
    __u32 next = 0, n = BATCH;
    __u64 now = now_ns();
    if (restart)
        ongoing = false;
    int rc = bpf_map_lookup_batch(fd, ongoing ? &cursor : NULL, &next, keys, bindings, &n, NULL);
    if (rc && rc != -ENOENT)
        return -1;
    if (!ongoing)
        has_peer = false;
    for (__u32 i = 0; i < n; i++) {
        if (bindings[i].seen + IDLE_NS < now) {
            struct binding current;
            if (bpf_map_lookup_elem(fd, &keys[i], &current))
                continue;
            if (current.seen + IDLE_NS < now) {
                if (bpf_map_delete_elem(fd, &keys[i]))
                    return -1;
                continue;
            }
        }
        if (bindings[i].peer)
            has_peer = true;
    }
    cursor = next;
    ongoing = !rc;
    return ongoing || has_peer;
}

static int run(int policy, int flows, struct weights *w)
{
    __u32 zero = 0;
    char line[64] = {0};
    size_t used = 0;
    int failed = 0;
    __u64 sweep = 0;
    fprintf(stderr, "nova-xdp attached, waiting for health samples\n");
    while (!draining) {
        struct pollfd input = { .fd = STDIN_FILENO, .events = POLLIN };
        int n = poll(&input, 1, 1000);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0) {
            failed = 1;
            break;
        }
        if (n) {
            char bytes[128];
            ssize_t len = read(STDIN_FILENO, bytes, sizeof(bytes));
            if (len <= 0) {
                failed = 1;
                break;
            }
            for (ssize_t i = 0; i < len; i++) {
                if (bytes[i] == '\n') {
                    line[used] = 0;
                    if (sample(line, w) || bpf_map_update_elem(policy, &zero, w, BPF_ANY)) {
                        failed = 1;
                        break;
                    }
                    used = 0;
                } else if (bytes[i] && used < sizeof(line) - 1) {
                    line[used++] = bytes[i];
                } else {
                    failed = 1;
                    break;
                }
            }
            if (failed)
                break;
        }
        if (now_ns() >= sweep) {
            if (collect(flows, false) < 0)
                return 1;
            sweep = now_ns() + NS;
        }
    }
    fprintf(stderr, "nova-xdp draining peer bindings, SIGINT forces immediate detach\n");
    w->expires = 0;
    if (bpf_map_update_elem(policy, &zero, w, BPF_ANY))
        return 1;
    bool restart = true;
    while (!immediate) {
        int active = collect(flows, restart);
        restart = false;
        if (active < 0)
            return 1;
        if (!active)
            break;
        usleep(100000);
    }
    return failed;
}

int main(int argc, char **argv)
{
    struct weights w = {0};
    int idx;
    if (argc != 5 || strcmp(argv[1], "--attach") ||
        !(idx = interface(argv[2], argv[3], argv[4], &w))) {
        fprintf(stderr, "Usage: nova-xdp --attach UP_ETHERNET LOCAL_IPV4_VIP PEER_UNICAST_MAC\n");
        return 2;
    }
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    int rc = 1;
    struct bpf_object *obj = bpf_object__open_mem(bytecode, sizeof(bytecode), NULL);
    if (!obj)
        return 1;
    if (!bpf_object__load(obj)) {
        int policy = bpf_object__find_map_fd_by_name(obj, "policy");
        int flows = bpf_object__find_map_fd_by_name(obj, "flows");
        struct bpf_program *p = bpf_object__find_program_by_name(obj, "nova_director");
        if (policy >= 0 && flows >= 0 && p) {
            /* BPF_LINK_CREATE refuses to take over another program's interface. */
            struct bpf_link *link = bpf_program__attach_xdp(p, idx);
            if (link) {
                rc = run(policy, flows, &w);
                bpf_link__destroy(link);
            }
        }
    }
    bpf_object__close(obj);
    if (rc)
        fprintf(stderr, "nova-xdp stopped, check interface, driver, BPF privileges and probe\n");
    return rc;
}
