/*
 * broken-sensor: a small sensor-polling daemon written the "Linux way".
 * It is intentionally NOT portable to QNX 8.0 so QNX Build Doctor has
 * something real to diagnose and fix. See ../../README.md.
 */
#include <math.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/sysinfo.h>
#include <unistd.h>

static double rms(const double *v, int n) {
    double s = 0;
    for (int i = 0; i < n; i++) s += v[i] * v[i];
    return sqrt(s / n);
}

int main(void) {
    struct sysinfo si;
    sysinfo(&si);
    printf("cpus=%d uptime=%ld\n", get_nprocs(), si.uptime);

    /* Raise our I/O privilege to read the sensor registers directly. */
    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1)
        perror("ThreadCtl(_NTO_TCTL_IO)");

    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in dst = {.sin_family = AF_INET, .sin_port = htons(9000)};
    double samples[4] = {1.0, 2.0, 3.0, 4.0};
    char buf[64];
    int len = snprintf(buf, sizeof buf, "rms=%.3f", rms(samples, 4));
    sendto(fd, buf, len, 0, (struct sockaddr *)&dst, sizeof dst);
    close(fd);
    return 0;
}
