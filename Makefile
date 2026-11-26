MGBA_PREFIX ?= $(shell brew --prefix mgba 2>/dev/null)
CFLAGS ?= -O2

ifneq ($(strip $(MGBA_PREFIX)),)
CPPFLAGS += -I$(MGBA_PREFIX)/include
LDFLAGS += -L$(MGBA_PREFIX)/lib -Wl,-rpath,$(MGBA_PREFIX)/lib
endif

build/boots.shot: harness/boots.shot.c
	mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) -std=c11 -Wall -Wextra $< $(LDFLAGS) -lmgba $(LDLIBS) -o $@
