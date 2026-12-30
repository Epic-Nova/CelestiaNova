# Build only on Linux. No implicit interface attachment.
CLANG ?= clang
CC ?= cc
MULTIARCH ?= $(shell $(CC) -dumpmachine)
BPF_INCLUDES ?= -I/usr/include/$(MULTIARCH)
CFLAGS ?= -O2 -Wall -Wextra -Werror
LDLIBS ?= -lbpf

.PHONY: all check check-kernel clean
all: director.bpf.o nova-xdp

director.bpf.o: director.bpf.c director.h
	$(CLANG) -O2 -g -target bpf -Wall -Werror $(BPF_INCLUDES) -c $< -o $@

director_blob.h: director.bpf.o
	python3 -c 'from pathlib import Path; print(",".join(map(str, Path("$<").read_bytes())))' > $@

nova-xdp: director.c director.h director_blob.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $< $(LDFLAGS) $(LDLIBS) -o $@

test-director: test_director.c director.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $< $(LDFLAGS) $(LDLIBS) -o $@

check: all test-director
	python3 -B -m unittest -v test_health

check-kernel: check
	./test-director ./director.bpf.o

clean:
	$(RM) director.bpf.o director_blob.h nova-xdp test-director
