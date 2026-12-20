CC = gcc
CPPFLAGS += -D_GNU_SOURCE -D_FILE_OFFSET_BITS=64
CFLAGS ?= -O2 -g
CFLAGS += -std=c11 -Wall -Wextra -Wpedantic
CPPFLAGS += -pthread
LDLIBS += -lcrypto -lz -pthread

objects = main.o common.o scan.o manifest.o snapshot.o restore.o store.o queue.o codec.o metrics.o

labvault: $(objects)
	$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

$(objects): labvault.h

snapshot-test.o queue-test.o: %-test.o: %.c labvault.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -DLABVAULT_TESTING -c -o $@ $<

labvault-test: $(filter-out snapshot.o queue.o,$(objects)) snapshot-test.o queue-test.o
	$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

RUN_DIR ?= results/local
REPORT_DIR ?= results/week4
PYTHON ?= python3

.PHONY: test clean pilot gui demo benchmark report audit
gui: labvault
	python3 labvault_gui.py

demo: labvault labvault-test
	python3 tests/gui_demo.py

benchmark: labvault
	$(PYTHON) bench.py --output "$(RUN_DIR)"
	$(PYTHON) summarize.py "$(RUN_DIR)"

report:
	$(PYTHON) report.py "$(REPORT_DIR)"

audit:
	$(PYTHON) summarize.py "$(REPORT_DIR)"

test: labvault labvault-test
	python3 tests/test_labvault.py

pilot: labvault
	python3 tests/storage_pilot.py

clean:
	$(RM) labvault labvault-test snapshot-test.o queue-test.o $(objects)
