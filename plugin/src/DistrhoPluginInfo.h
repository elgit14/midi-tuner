#ifndef DISTRHO_PLUGIN_INFO_H_INCLUDED
#define DISTRHO_PLUGIN_INFO_H_INCLUDED

#define DISTRHO_PLUGIN_BRAND   "MIDI Tuner"
#define DISTRHO_PLUGIN_NAME    "MIDI Tuner"
#define DISTRHO_PLUGIN_URI     "urn:midituner:midituner"
#define DISTRHO_PLUGIN_CLAP_ID "local.midituner.midituner"

#define DISTRHO_PLUGIN_BRAND_ID  MTnr
#define DISTRHO_PLUGIN_UNIQUE_ID MTun

#define DISTRHO_PLUGIN_HAS_UI           0
#define DISTRHO_PLUGIN_IS_RT_SAFE       1
#define DISTRHO_PLUGIN_IS_SYNTH         0
#define DISTRHO_PLUGIN_NUM_INPUTS       2
#define DISTRHO_PLUGIN_NUM_OUTPUTS      2
#define DISTRHO_PLUGIN_WANT_LATENCY     1
#define DISTRHO_PLUGIN_WANT_MIDI_INPUT  1
#define DISTRHO_PLUGIN_WANT_MIDI_OUTPUT 0

#define DISTRHO_PLUGIN_VST3_CATEGORIES  "Fx|Pitch Shift"
#define DISTRHO_PLUGIN_CLAP_FEATURES    "audio-effect", "pitch-correction", "stereo"
#define DISTRHO_PLUGIN_LV2_CATEGORY     "lv2:PitchPlugin"

#endif
