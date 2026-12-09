# Build with the QNX toolchain (source qnxsdp-env.sh first):  make
CC = qcc
CFLAGS = -Vgcc_ntox86_64 -O2 -Wall
LDLIBS = -lrt -lpthread

sensor: sensor.c
	$(CC) $(CFLAGS) -o $@ $< $(LDLIBS)

clean:
	rm -f sensor
