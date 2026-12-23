#include "nikon_scene.h"

#include <stdint.h>
#include <stdio.h>

int main(int argc, char **argv)
{
  if(argc != 3) return 2;
  FILE *input = fopen(argv[1], "rb");
  FILE *output = fopen(argv[2], "wb");
  if(!input || !output) return 3;
  uint32_t count = 0;
  if(fread(&count, sizeof(count), 1, input) != 1) return 4;
  if(fwrite(&count, sizeof(count), 1, output) != 1) return 5;
  for(uint32_t i = 0; i < count; i++)
  {
    int16_t body_q14[9];
    int32_t key[2];
    int32_t group = 0;  /* enum nikon_scene_group */
    int32_t auxiliary = 0, gate = 0;
    double camera_rgb[3];
    float input_rgba[4];
    int32_t status = 0, blend = 0, q9[2] = {0, 0};
    float output_rgba[4] = {0, 0, 0, 0};
    double expected_rgb[3] = {0, 0, 0}, wrapper_expected_rgb[3] = {0, 0, 0};
    double wrapper_input_rgb[3];
    nikon_scene_state state;
    if(fread(body_q14, sizeof(body_q14), 1, input) != 1
       || fread(key, sizeof(key), 1, input) != 1
       || fread(&group, sizeof(group), 1, input) != 1
       || fread(&auxiliary, sizeof(auxiliary), 1, input) != 1
       || fread(&gate, sizeof(gate), 1, input) != 1
       || fread(camera_rgb, sizeof(camera_rgb), 1, input) != 1
       || fread(input_rgba, sizeof(input_rgba), 1, input) != 1) return 6;
    status = nikon_scene_prepare(group, body_q14, key, auxiliary, gate, &state);
    if(status == 0)
    {
      blend = state.blend;
      q9[0] = state.q9[0];
      q9[1] = state.q9[1];
      status = nikon_scene_apply(&state, camera_rgb, expected_rgb);
      for(int c = 0; c < 3; c++) wrapper_input_rgb[c] = (double)input_rgba[c];
      if(status == 0) status = nikon_scene_apply(&state, wrapper_input_rgb, wrapper_expected_rgb);
      if(status == 0) status = nikon_scene_pixel(&state, input_rgba, output_rgba);
    }
    if(fwrite(&status, sizeof(status), 1, output) != 1
       || fwrite(&blend, sizeof(blend), 1, output) != 1
       || fwrite(q9, sizeof(q9), 1, output) != 1
       || fwrite(expected_rgb, sizeof(expected_rgb), 1, output) != 1
       || fwrite(wrapper_expected_rgb, sizeof(wrapper_expected_rgb), 1, output) != 1
       || fwrite(output_rgba, sizeof(output_rgba), 1, output) != 1) return 7;
  }
  return fgetc(input) == EOF && fclose(input) == 0 && fclose(output) == 0 ? 0 : 8;
}
