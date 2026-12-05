CC     = gcc
CFLAGS = -O2 -Wall -Wextra -std=c11 -pthread

rt_tasks: rt_tasks.c
	$(CC) $(CFLAGS) -o $@ $<

# Lance le scénario depuis la racine du dépôt (le nœud B doit tourner sur 9102).
run: rt_tasks
	mkdir -p ../experiments/node_c_sched
	cd .. && node_c_sched/rt_tasks

clean:
	rm -f rt_tasks

.PHONY: run clean
