# User-space tests for the RK818 state-of-charge estimator.
CC ?= gcc
CFLAGS ?= -O1 -g -Wall -Wextra -Werror -std=gnu11 -fsanitize=undefined -fno-sanitize-recover

test: test_gauge
	./test_gauge

test_gauge: test_gauge.c ../rk818_gauge.c ../rk818_gauge.h
	$(CC) $(CFLAGS) -o $@ test_gauge.c ../rk818_gauge.c

clean:
	rm -f test_gauge

.PHONY: test clean
