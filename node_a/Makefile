CC     = gcc
CFLAGS = -O2 -Wall -Wextra -std=c11 -pthread
COMMON = ../common/net.c ../common/net.h

all: node_a demo_resources race_experiment prio_inversion

node_a: node_a.c resources.c resources.h $(COMMON)
	$(CC) $(CFLAGS) -o $@ node_a.c resources.c ../common/net.c -lm

demo_resources: demo_resources.c resources.c resources.h
	$(CC) $(CFLAGS) -o $@ demo_resources.c resources.c

race_experiment: race_experiment.c resources.c resources.h
	$(CC) $(CFLAGS) -o $@ race_experiment.c resources.c

prio_inversion: prio_inversion.c
	$(CC) $(CFLAGS) -o $@ prio_inversion.c

# Expériences M4 (depuis node_a/)
race: race_experiment
	./race_experiment

inversion: prio_inversion
	sudo ./prio_inversion

clean:
	rm -f node_a demo_resources race_experiment prio_inversion

.PHONY: all race inversion clean
