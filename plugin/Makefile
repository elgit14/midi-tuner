#!/usr/bin/make -f
# Compilar:   git submodule update --init --recursive   (descarga DPF)
#             make                       -> Linux (VST2/VST3/CLAP)
#             make CC=x86_64-w64-mingw32-gcc CXX=x86_64-w64-mingw32-g++   -> Windows
NAME = MIDI-Tuner
FILES_DSP = src/MidiTunerPlugin.cpp
DPF_PATH = dpf
DPF_TARGET_DIR ?= $(CURDIR)/bin
DPF_BUILD_DIR ?= $(CURDIR)/build
include dpf/Makefile.plugins.mk
BUILD_CXX_FLAGS += -I$(CURDIR)/src -O3 -ffast-math
TARGETS += vst2 vst3 clap
all: $(TARGETS)
