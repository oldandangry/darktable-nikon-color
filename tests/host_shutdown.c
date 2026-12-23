/* Exercise the matching libdarktable's exported atomic shutdown setter. */
#include "develop/pixelpipe_hb.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

#define ROUNDS 3000
static dt_dev_pixelpipe_t pipe_state;
static pthread_barrier_t start, done;

static void *send_stops(void *value)
{
  const dt_dev_pixelpipe_stopper_t stop = *(const dt_dev_pixelpipe_stopper_t *)value;
  for(int i = 0; i < ROUNDS; i++)
  {
    pthread_barrier_wait(&start);
    dt_dev_pixelpipe_set_shutdown(&pipe_state, stop);
    pthread_barrier_wait(&done);
  }
  return NULL;
}

/* The word after two requests in a row to a pipe in the given state. */
static int check_pair(const int state, const dt_dev_pixelpipe_stopper_t first,
                      const dt_dev_pixelpipe_stopper_t second, const int expected)
{
  dt_atomic_set_int(&pipe_state.shutdown, state);
  dt_dev_pixelpipe_set_shutdown(&pipe_state, first);
  dt_dev_pixelpipe_set_shutdown(&pipe_state, second);
  const int word = dt_atomic_get_int(&pipe_state.shutdown);
  if(word == expected) return 0;
  fprintf(stderr, "requests %d, %d to a pipe in state %d left %d, expected %d\n", first, second, state, word,
          expected);
  return 1;
}

int main(void)
{
  if(DT_DEV_PIXELPIPE_STOP_ERROR <= DT_DEV_PIXELPIPE_PROCESSING)
  { fprintf(stderr, "the terminal error does not count as a stop\n"); return 1; }
  static const dt_dev_pixelpipe_stopper_t requests[] =
  {
    DT_DEV_PIXELPIPE_STOP_NO, DT_DEV_PIXELPIPE_PROCESSING, DT_DEV_PIXELPIPE_STOP_NODES, DT_DEV_PIXELPIPE_STOP_HQ,
    DT_DEV_PIXELPIPE_STOP_ZOOM, DT_DEV_PIXELPIPE_STOP_DATA, DT_DEV_PIXELPIPE_STOP_PIECE, DT_DEV_PIXELPIPE_STOP_ERROR
  };
  const int count = sizeof(requests) / sizeof(requests[0]);
  int failed = 0;
  for(int i = 0; i < count; i++)
    for(int state = DT_DEV_PIXELPIPE_STOP_NO; state <= DT_DEV_PIXELPIPE_PROCESSING; state++)
    {
      failed |= check_pair(state, DT_DEV_PIXELPIPE_STOP_ERROR, requests[i], DT_DEV_PIXELPIPE_STOP_ERROR);
      failed |= check_pair(state, requests[i], DT_DEV_PIXELPIPE_STOP_ERROR, DT_DEV_PIXELPIPE_STOP_ERROR);
    }
  /* Stock's rules for every other request: the first one to a processing pipe
   * stays, and a pipe that is not processing takes none. */
  for(int i = 2; i < count - 1; i++)
    for(int k = 2; k < count - 1; k++)
    {
      failed |= check_pair(DT_DEV_PIXELPIPE_PROCESSING, requests[i], requests[k], requests[i]);
      failed |= check_pair(DT_DEV_PIXELPIPE_STOP_NO, requests[i], requests[k], DT_DEV_PIXELPIPE_STOP_NO);
    }
  if(failed) return 1;
  const dt_dev_pixelpipe_stopper_t error = DT_DEV_PIXELPIPE_STOP_ERROR;
  const dt_dev_pixelpipe_stopper_t cancel = DT_DEV_PIXELPIPE_STOP_NODES;
  pthread_t a, b;
  if(pthread_barrier_init(&start, NULL, 3) || pthread_barrier_init(&done, NULL, 3)
     || dt_pthread_create(&a, send_stops, (void *)&error)
     || dt_pthread_create(&b, send_stops, (void *)&cancel)) return 2;
  int lost = 0;
  for(int i = 0; i < ROUNDS; i++)
  {
    dt_atomic_set_int(&pipe_state.shutdown, DT_DEV_PIXELPIPE_PROCESSING);
    pthread_barrier_wait(&start);
    pthread_barrier_wait(&done);
    if(dt_atomic_get_int(&pipe_state.shutdown) != DT_DEV_PIXELPIPE_STOP_ERROR) lost++;
  }
  pthread_join(a, NULL);
  pthread_join(b, NULL);
  pthread_barrier_destroy(&start);
  pthread_barrier_destroy(&done);
  if(lost) { fprintf(stderr, "terminal stop lost in %d/%d concurrent rounds\n", lost, ROUNDS); return 1; }
  printf("PASS libdarktable setter: the terminal error replaces and outlasts every request, stock's rules for the "
         "others, and %d concurrent ERROR/cancel races\n", ROUNDS);
  return 0;
}
