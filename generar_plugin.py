#!/usr/bin/env python3
# VOX-AI (Iver Chambi) - Edicion Hardware Final con BinaryData (Parte 1/2)
import os

FILES = {}

FILES[".github/workflows/build.yml"] = r'''name: Build VOX-AI (Windows VST3)
on:
  push:
  workflow_dispatch:
jobs:
  windows:
    runs-on: windows-2022
    steps:
      - uses: actions/checkout@v4
      - name: Generate sources
        run: python generar_plugin.py
      - name: Configure
        run: cmake -S . -B build -G "Visual Studio 17 2022" -A x64
      - name: Build
        run: cmake --build build --config Release --target VOXAI_VST3 --parallel
      - uses: actions/upload-artifact@v4
        with:
          name: VOX-AI-Windows-VST3
          path: build/VOXAI_artefacts/Release/VST3/
          if-no-files-found: error
'''

FILES["CMakeLists.txt"] = r'''cmake_minimum_required(VERSION 3.22)
project(VOXAI VERSION 3.0.0 LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

include(FetchContent)
FetchContent_Declare(JUCE
    GIT_REPOSITORY https://github.com/juce-framework/JUCE.git
    GIT_TAG 8.0.8
    GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(JUCE)

juce_add_binary_data(VOXAIAssets
    SOURCES
        Resources/chassis.png
        Resources/knob_cyan.png)

juce_add_plugin(VOXAI
    PRODUCT_NAME "VOX-AI"
    COMPANY_NAME "Iver Chambi"
    PLUGIN_MANUFACTURER_CODE Ivch
    PLUGIN_CODE Voxa
    FORMATS VST3
    IS_SYNTH FALSE
    NEEDS_MIDI_INPUT FALSE
    NEEDS_MIDI_OUTPUT FALSE
    VST3_CATEGORIES Fx Dynamics
    COPY_PLUGIN_AFTER_BUILD FALSE)

file(GLOB VOXAI_SOURCES CONFIGURE_DEPENDS Source/*.cpp)
target_sources(VOXAI PRIVATE ${VOXAI_SOURCES})
target_compile_definitions(VOXAI PUBLIC JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0 JUCE_VST3_CAN_REPLACE_VST2=0 JUCE_DISPLAY_SPLASH_SCREEN=0)
target_link_libraries(VOXAI PRIVATE VOXAIAssets juce::juce_audio_utils juce::juce_dsp PUBLIC juce::juce_recommended_config_flags juce::juce_recommended_lto_flags juce::juce_recommended_warning_flags)
'''

FILES["Source/PluginProcessor.h"] = r'''#pragma once
#include <juce_audio_processors/juce_audio_processors.h>
#include <juce_dsp/juce_dsp.h>
#include <array>
#include <atomic>
#include <memory>
#include <vector>

namespace vox
{
inline float dbToGain (float db) { return std::pow (10.0f, db * 0.05f); }
inline float timeCoef (float s, double sr) { return std::exp (-1.0f / (float) (std::max (1.0e-5f, s) * sr)); }

struct Biquad
{
    float b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0;
    float z1[2] {}, z2[2] {};
    void set (const juce::IIRCoefficients& c) { b0 = c.coefficients[0]; b1 = c.coefficients[1]; b2 = c.coefficients[2]; a1 = c.coefficients[3]; a2 = c.coefficients[4]; }
    float process (int ch, float x) { float y = b0 * x + z1[ch]; z1[ch] = b1 * x - a1 * y + z2[ch]; z2[ch] = b2 * x - a2 * y; return y; }
    void reset() { z1[0] = z1[1] = z2[0] = z2[1] = 0; }
};

struct BandPass
{
    float a1 = 0, a2 = 0, a3 = 0, k = 1, s1[2] {}, s2[2] {};
    void set (float freq, float q, double sr) { float g = std::tan (juce::MathConstants<float>::pi * juce::jmin (freq, (float) sr * 0.45f) / (float) sr); k = 1.0f / q; a1 = 1.0f / (1.0f + g * (g + k)); a2 = g * a1; a3 = g * a2; }
    float process (int ch, float x) { float v3 = x - s2[ch], v1 = a1 * s1[ch] + a2 * v3, v2 = s2[ch] + a2 * s1[ch] + a3 * v3; s1[ch] = 2.0f * v1 - s1[ch]; s2[ch] = 2.0f * v2 - s2[ch]; return k * v1; }
    void reset() { s1[0] = s1[1] = s2[0] = s2[1] = 0; }
};

struct OverSampler
{
    std::unique_ptr<juce::dsp::Oversampling<float>> os[4];
    void prepare (int maxBlock)
    {
        for (int i = 0; i < 4; ++i)
        {
            os[i] = std::make_unique<juce::dsp::Oversampling<float>> ((size_t) 2, (size_t) (i + 1), juce::dsp::Oversampling<float>::filterHalfBandPolyphaseIIR, true, true);
            os[i]->initProcessing ((size_t) maxBlock);
        }
    }
    void reset() { for (auto& o : os) if (o) o->reset(); }
};
// Pitch Engine limpio sin clipping ni division destructiva
class PitchEngine
{
public:
    struct Settings { float center = 0.0f, formant = 0.0f; int root = 0; bool minor = true; };
    void prepare (double sampleRate);
    void process (juce::AudioBuffer<float>& buffer, const Settings& s);
    int getLatency() const { return latency; }
    std::atomic<float> currentMidi { 0.0f }, currentTarget { 0.0f };
    std::atomic<bool> isVoiced { false };
private:
    void detect();
    void renderGrain (float formantRatio);
    float nearestScaleNote (float midi, int root, bool minor) const;
    static constexpr int ringSize = 1 << 16, ringMask = ringSize - 1, yinWindow = 512, yinMaxLag = 200;
    double sr = 44100.0, nextSynth = 0;
    int latency = 2048, maxPeriod = 630, decim = 4, decimCount = 0, hopCount = 0, dsWrite = 0;
    float decimSum = 0, period = 220.0f, detectedMidi = 0, ratio = 1.0f;
    bool voiced = false;
    juce::int64 writePos = 0;
    std::array<std::vector<float>, 2> in, out;
    std::vector<float> norm;
    std::array<float, 2048> ds {};
    std::array<float, yinWindow + yinMaxLag> frame {};
    std::array<float, yinMaxLag + 1> diff {};
};

class StereoDelay
{
public:
    void prepare (double sr)
    {
        sampleRate = sr;
        int maxS = (int) (sr * 2.5);
        buf[0].assign ((size_t) maxS, 0.0f);
        buf[1].assign ((size_t) maxS, 0.0f);
        writeIdx = 0;
        lpL = lpR = 0.0f;
    }
    void process (float& l, float& r, float timeMs, float feedback, float tone, float mix)
    {
        if (mix <= 0.002f || buf[0].empty()) return;
        int sz = (int) buf[0].size();
        int dL = juce::jlimit (1, sz - 2, (int) (timeMs * 0.001f * (float) sampleRate));
        int dR = juce::jlimit (1, sz - 2, (int) (timeMs * 1.333f * 0.001f * (float) sampleRate));
        float rL = buf[0][(size_t) ((writeIdx - dL + sz) % sz)];
        float rR = buf[1][(size_t) ((writeIdx - dR + sz) % sz)];
        float damp = juce::jlimit (0.1f, 0.92f, 0.25f + tone * 0.65f);
        lpL += damp * (rL - lpL);
        lpR += damp * (rR - lpR);
        float fb = juce::jlimit (0.0f, 0.75f, feedback);
        buf[0][(size_t) writeIdx] = l + lpR * fb;
        buf[1][(size_t) writeIdx] = r + lpL * fb;
        writeIdx = (writeIdx + 1) % sz;
        l += lpL * mix * 0.55f;
        r += lpR * mix * 0.55f;
    }
private:
    double sampleRate = 44100.0;
    std::vector<float> buf[2];
    int writeIdx = 0;
    float lpL = 0.0f, lpR = 0.0f;
};
} // namespace vox

class VoxAIAudioProcessor : public juce::AudioProcessor, private juce::Thread, private juce::AsyncUpdater
{
public:
    VoxAIAudioProcessor();
    ~VoxAIAudioProcessor() override;
    void prepareToPlay (double sampleRate, int samplesPerBlock) override;
    void releaseResources() override {}
    bool isBusesLayoutSupported (const BusesLayout& layouts) const override;
    void processBlock (juce::AudioBuffer<float>&, juce::MidiBuffer&) override;
    using AudioProcessor::processBlock;
    juce::AudioProcessorEditor* createEditor() override;
    bool hasEditor() const override { return true; }
    const juce::String getName() const override { return "VOX-AI"; }
    bool acceptsMidi() const override { return false; }
    bool producesMidi() const override { return false; }
    double getTailLengthSeconds() const override { return 4.0; }
    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return "Default"; }
    void changeProgramName (int, const juce::String&) override {}
    void getStateInformation (juce::MemoryBlock&) override;
    void setStateInformation (const void*, int) override;
    juce::AudioProcessorParameter* getBypassParameter() const override;

    void startListening();
    void applyStylePreset (int styleIndex);
    int getListenState() const { return listenState.load(); }
    float getListenProgress() const { return listenProgress.load(); }
    juce::AudioProcessorValueTreeState apvts;
    vox::PitchEngine pitch;
    std::atomic<int> listenState { 0 };
    std::atomic<float> listenProgress { 0.0f };

    // Niveles en tiempo real para animar LEDs, aguja y espectro
    float vuIn = 0.0f, vuOut = 0.0f, vuGr = 0.0f;
    float ledGate = 0.0f, ledPreamp = 0.0f, ledSooth = 0.0f, ledComp = 0.0f, ledDeEss = 0.0f;
    float ledParComp = 0.0f, ledChorus = 0.0f, ledDelay = 0.0f, ledReverb = 0.0f;
    std::array<float, 64> specBands {};

private:
    juce::AudioProcessorValueTreeState::ParameterLayout createParameterLayout();
    void run() override;
    void handleAsyncUpdate() override;

    juce::AudioBuffer<float> dryDelayBuf, parBuf;
    int dryWritePos = 0;
    vox::OverSampler oversampler;
    vox::Biquad hpf[2], lowShelf[2], highShelf[2], deEsserBell[2], soothBell[2];
    vox::BandPass deEsserDetector;
    vox::StereoDelay delay;
    juce::dsp::Chorus<float> chorus;
    juce::dsp::Reverb reverb;
    float gateEnv = 0.0f, fetEnv = 0.0f, optoEnv = 0.0f, parEnv = 0.0f, deEssEnv = 0.0f, duckEnv = 0.0f;
    std::vector<float> capVoice;
    int capPos = 0;
    bool lastListenParam = false;
    std::vector<std::pair<juce::String, float>> analysisResult;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessor)
};
'''
FILES["Source/PluginProcessor.cpp"] = r'''#include "PluginProcessor.h"
#include "PluginEditor.h"

namespace vox
{
void PitchEngine::prepare (double sampleRate)
{
    sr = sampleRate;
    for (int c = 0; c < 2; ++c) { in[c].assign (ringSize, 0.0f); out[c].assign (ringSize, 0.0f); }
    norm.assign (ringSize, 0.0f);
    writePos = 0; nextSynth = 0.0; dsWrite = 0; decimCount = 0; hopCount = 0;
}

void PitchEngine::process (juce::AudioBuffer<float>& buffer, const Settings& s)
{
    const int numSamples = buffer.getNumSamples();
    const int numCh = juce::jmin (2, buffer.getNumChannels());

    // Si Pitch Center es 0 y Formant es 0, pasa la voz 100% limpia sin alterar granos
    const bool bypassPitch = (s.center <= 0.01f && std::abs (s.formant) <= 0.05f);

    for (int i = 0; i < numSamples; ++i)
    {
        float mono = 0.0f;
        for (int c = 0; c < numCh; ++c) { float x = buffer.getSample (c, i); in[c][(size_t) (writePos & ringMask)] = x; mono += x; }
        mono /= (float) juce::jmax (1, numCh);
        decimSum += mono;
        if (++decimCount >= decim)
        {
            ds[(size_t) (dsWrite & 2047)] = decimSum / (float) decim; dsWrite++; decimSum = 0.0f; decimCount = 0;
            if (++hopCount >= 64)
            {
                hopCount = 0; detect();
                if (! voiced) ratio = 1.0f;
                else
                {
                    float target = nearestScaleNote (detectedMidi, s.root, s.minor);
                    float corrected = detectedMidi + (target - detectedMidi) * s.center;
                    currentTarget.store (corrected);
                    ratio = std::pow (2.0f, (corrected - detectedMidi) / 12.0f);
                }
            }
        }

        if (bypassPitch)
        {
            size_t readIdx = (size_t) ((writePos - latency) & ringMask);
            for (int c = 0; c < numCh; ++c) { buffer.setSample (c, i, in[c][readIdx]); out[c][readIdx] = 0.0f; }
            norm[readIdx] = 0.0f; writePos++;
            continue;
        }

        while (nextSynth < (double) writePos - latency)
        {
            renderGrain (std::pow (2.0f, s.formant / 12.0f));
            nextSynth += juce::jlimit (45.0, (double) maxPeriod, (double) period / juce::jlimit (0.5f, 2.0f, ratio));
        }

        size_t readIdx = (size_t) ((writePos - latency) & ringMask);
        float wNorm = norm[readIdx];
        for (int c = 0; c < numCh; ++c)
        {
            float sample = (wNorm > 0.25f) ? (out[c][readIdx] / wNorm) : in[c][readIdx];
            buffer.setSample (c, i, sample);
            out[c][readIdx] = 0.0f;
        }
        norm[readIdx] = 0.0f; writePos++;
    }
}

void PitchEngine::detect()
{
    int start = dsWrite - (yinWindow + yinMaxLag);
    for (int i = 0; i < yinWindow + yinMaxLag; ++i) frame[(size_t) i] = ds[(size_t) ((start + i) & 2047)];
    float energy = 0.0f;
    for (int i = 0; i < yinWindow; ++i) energy += frame[(size_t) i] * frame[(size_t) i];
    if (energy < 1.0e-5f) { voiced = false; isVoiced.store (false); return; }
    diff[0] = 1.0f; float runningSum = 0.0f; int bestTau = -1;
    for (int tau = 1; tau <= yinMaxLag; ++tau)
    {
        float d = 0.0f;
        for (int j = 0; j < yinWindow; ++j) { float delta = frame[(size_t) j] - frame[(size_t) (j + tau)]; d += delta * delta; }
        runningSum += d; diff[(size_t) tau] = d * (float) tau / juce::jmax (1.0e-9f, runningSum);
        if (tau > 12 && diff[(size_t) tau] < 0.18f && bestTau < 0) bestTau = tau;
    }
    if (bestTau > 0)
    {
        voiced = true; isVoiced.store (true);
        period = (float) (bestTau * decim);
        detectedMidi = 69.0f + 12.0f * std::log2 (juce::jmax (20.0f, (float) sr / period) / 440.0f);
        currentMidi.store (detectedMidi);
    }
    else { voiced = false; isVoiced.store (false); }
}
void PitchEngine::renderGrain (float formantRatio)
{
    int halfWin = juce::jlimit (48, 512, juce::roundToInt (period));
    juce::int64 centerIn = writePos - latency, centerOut = (juce::int64) std::llround (nextSynth);
    for (int k = -halfWin; k <= halfWin; ++k)
    {
        float win = 0.5f * (1.0f + std::cos (juce::MathConstants<float>::pi * (float) k / (float) halfWin));
        double srcOffset = (double) k * (double) formantRatio;
        juce::int64 idx0 = centerIn + (juce::int64) std::floor (srcOffset);
        float frac = (float) (srcOffset - std::floor (srcOffset));
        size_t outIdx = (size_t) ((centerOut + k) & ringMask);
        for (int c = 0; c < 2; ++c) { float s0 = in[c][(size_t) (idx0 & ringMask)], s1 = in[c][(size_t) ((idx0 + 1) & ringMask)]; out[c][outIdx] += (s0 + frac * (s1 - s0)) * win; }
        norm[outIdx] += win;
    }
}

float PitchEngine::nearestScaleNote (float midi, int root, bool minor) const
{
    static constexpr int maj[7] = { 0, 2, 4, 5, 7, 9, 11 }, min[7] = { 0, 2, 3, 5, 7, 8, 10 };
    const int* sc = minor ? min : maj;
    int oct = (int) std::floor (midi / 12.0f); float best = std::round (midi), minD = 100.0f;
    for (int o = oct - 1; o <= oct + 1; ++o) for (int i = 0; i < 7; ++i) { float cand = (float) (o * 12 + root + sc[i]), d = std::abs (midi - cand); if (d < minD) { minD = d; best = cand; } }
    return best;
}
} // namespace vox

VoxAIAudioProcessor::VoxAIAudioProcessor()
    : AudioProcessor (BusesProperties().withInput ("Input", juce::AudioChannelSet::stereo(), true).withOutput ("Output", juce::AudioChannelSet::stereo(), true).withInput ("Sidechain", juce::AudioChannelSet::stereo(), false)),
      Thread ("VOX-AI"), apvts (*this, nullptr, "PARAMETERS", createParameterLayout()) {}

VoxAIAudioProcessor::~VoxAIAudioProcessor() { stopThread (1000); }

juce::AudioProcessorValueTreeState::ParameterLayout VoxAIAudioProcessor::createParameterLayout()
{
    std::vector<std::unique_ptr<juce::RangedAudioParameter>> p;
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("bypass",    "Bypass",      false));
    p.push_back (std::make_unique<juce::AudioParameterChoice>("osMode",    "Oversample",  juce::StringArray { "2x", "4x", "8x", "16x" }, 0));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("mix",       "Wet/Dry",     0.0f, 100.0f, 100.0f));
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("autoGain",  "Auto Gain",   false));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("outTrim",   "Output",     -24.0f, 18.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("scEnable",  "Sidechain",   false));

    p.push_back (std::make_unique<juce::AudioParameterBool>  ("aiListen",  "AI Listen",   false));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("aiInt",     "AI Intensity",0.0f, 100.0f, 65.0f));
    p.push_back (std::make_unique<juce::AudioParameterChoice>("aiStyle",   "AI Style",    juce::StringArray { "Pop Modern", "Urban Trap", "Podcast Voice" }, 0));

    p.push_back (std::make_unique<juce::AudioParameterFloat> ("tuneCenter","Pitch Center",0.0f, 100.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("tuneDrift", "Pitch Drift", 0.0f, 100.0f, 35.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("formant",   "Formant",    -12.0f, 12.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("autoSnap",  "Auto Snap",   true));

    p.push_back (std::make_unique<juce::AudioParameterFloat> ("gateThresh","Gate Thresh",-80.0f, -10.0f, -65.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("gateRed",   "Gate Red",    0.0f, 100.0f, 30.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("inGain",    "Input Gain", -12.0f, 12.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("hpfFreq",   "High-Pass",   20.0f, 250.0f, 80.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("preDrive",  "Pre Drive",   0.0f, 100.0f, 10.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("soothDepth","Sooth Depth", 0.0f, 100.0f, 25.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("fetAtk",    "FET Attack",  0.0f, 100.0f, 30.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("fetRel",    "FET Release", 0.0f, 100.0f, 40.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("compPeak",  "Peak Red",    0.0f, 100.0f, 30.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("compGain",  "Opto Gain",  -12.0f, 18.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("deEss",     "De-Esser",    0.0f, 100.0f, 25.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("airGain",   "Air Shine",  -12.0f, 12.0f, 2.0f));

    p.push_back (std::make_unique<juce::AudioParameterFloat> ("parSend",   "Par Comp",    0.0f, 100.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("chorusMix", "Chorus Send", 0.0f, 100.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayTime", "Delay Time",  60.0f, 900.0f, 280.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayFb",   "Delay FB",    0.0f, 80.0f, 25.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayMix",  "Delay Send",  0.0f, 100.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("revSize",   "Rev Decay",   0.0f, 100.0f, 45.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("revDamp",   "Rev Damp",    0.0f, 100.0f, 50.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("revMix",    "Rev Send",    0.0f, 100.0f, 0.0f));
    return { p.begin(), p.end() };
}

juce::AudioProcessorParameter* VoxAIAudioProcessor::getBypassParameter() const { return apvts.getParameter ("bypass"); }
bool VoxAIAudioProcessor::isBusesLayoutSupported (const BusesLayout& l) const { return l.getMainOutputChannelSet() == juce::AudioChannelSet::stereo() && l.getMainInputChannelSet() == juce::AudioChannelSet::stereo(); }
void VoxAIAudioProcessor::prepareToPlay (double sr, int maxBlock)
{
oversampler.prepare (maxBlock); pitch.prepare (sr); delay.prepare (sr);
dryDelayBuf.setSize (2, pitch.getLatency() + maxBlock + 64);
dryDelayBuf.clear(); dryWritePos = 0;
parBuf.setSize (2, maxBlock);
juce::dsp::ProcessSpec spec { sr, (juce::uint32) maxBlock, 2 };
chorus.prepare (spec); chorus.setRate (0.8f); chorus.setDepth (0.20f); chorus.setCentreDelay (13.0f); chorus.setFeedback (0.05f);
reverb.prepare (spec);
for (int c = 0; c < 2; ++c) { hpf[c].reset(); lowShelf[c].reset(); highShelf[c].reset(); deEsserBell[c].reset(); soothBell[c].reset(); }
deEsserDetector.set (6800.0f, 2.5f, sr); deEsserDetector.reset();
capVoice.assign ((size_t) (sr * 3.0), 0.0f); setLatencySamples (pitch.getLatency());
}
void VoxAIAudioProcessor::processBlock (juce::AudioBuffer<float>& buffer, juce::MidiBuffer&)
{
juce::ScopedNoDenormals noDenormals;
int numSamples = buffer.getNumSamples();
if (numSamples == 0) return;
auto mainIn = getBusBuffer (buffer, true, 0), mainOut = getBusBuffer (buffer, false, 0);
vuIn = mainIn.getMagnitude (0, 0, numSamples);
if (apvts.getRawParameterValue ("bypass")->load() > 0.5f)
{
vuOut = vuIn; vuGr = 0.0f;
ledGate = ledPreamp = ledSooth = ledComp = ledDeEss = ledParComp = ledChorus = ledDelay = ledReverb = 0.0f;
return;
}
// Guardar señal limpia compensada con latencia exacta (cero doble voz en Wet/Dry)
int dSize = dryDelayBuf.getNumSamples();
int lat = pitch.getLatency();
juce::AudioBuffer<float> alignedDry (2, numSamples);
for (int i = 0; i < numSamples; ++i)
{
int readP = (dryWritePos - lat + dSize) % dSize;
for (int c = 0; c < 2; ++c)
{
alignedDry.setSample (c, i, dryDelayBuf.getSample (c, readP));
dryDelayBuf.setSample (c, dryWritePos, mainIn.getSample (c, i));
}
dryWritePos = (dryWritePos + 1) % dSize;
}
// AI Listen
bool listenParam = apvts.getRawParameterValue ("aiListen")->load() > 0.5f;
if (listenParam && ! lastListenParam) startListening();
lastListenParam = listenParam;
if (listenState.load() == 1)
{
for (int i = 0; i < numSamples; ++i)
{
if (capPos < (int) capVoice.size()) { capVoice[(size_t) capPos++] = 0.5f * (mainIn.getSample (0, i) + mainIn.getSample (1, i)); listenProgress.store ((float) capPos / (float) capVoice.size()); }
else { listenState.store (2); startThread(); break; }
}
}
// 1. Pitch Engine
vox::PitchEngine::Settings ps { apvts.getRawParameterValue ("tuneCenter")->load() * 0.01f, apvts.getRawParameterValue ("formant")->load(), 0, true };
pitch.process (mainIn, ps);
// 2. Gate & Input Gain
double sr = getSampleRate();
float gThresh = vox::dbToGain (apvts.getRawParameterValue ("gateThresh")->load());
float gRed    = apvts.getRawParameterValue ("gateRed")->load() * 0.01f;
float inG     = vox::dbToGain (apvts.getRawParameterValue ("inGain")->load());
for (int i = 0; i < numSamples; ++i)
{
float lvl = std::max (std::abs (mainIn.getSample (0, i)), std::abs (mainIn.getSample (1, i)));
gateEnv = 0.992f * gateEnv + 0.008f * lvl;
float gGain = (gateEnv < gThresh) ? (1.0f - gRed * 0.85f) : 1.0f;
for (int c = 0; c < 2; ++c) mainIn.setSample (c, i, mainIn.getSample (c, i) * gGain * inG);
}
ledGate = juce::jlimit (0.0f, 1.0f, gateEnv * 4.5f);
// 3. EQ, Reso-Soothe & De-Esser
float hpfV = apvts.getRawParameterValue ("hpfFreq")->load();
float airV = apvts.getRawParameterValue ("airGain")->load();
float deEss = apvts.getRawParameterValue ("deEss")->load() * 0.01f;
float sooth = apvts.getRawParameterValue ("soothDepth")->load() * 0.01f;
for (int c = 0; c < 2; ++c)
{
hpf[c].set (juce::IIRCoefficients::makeHighPass (sr, hpfV));
soothBell[c].set (juce::IIRCoefficients::makePeakFilter (sr, 2800.0, 3.0, vox::dbToGain (-sooth * 4.5f)));
highShelf[c].set (juce::IIRCoefficients::makeHighShelf (sr, 11500.0, 0.707, vox::dbToGain (airV)));
}
for (int i = 0; i < numSamples; ++i)
{
float sib = std::abs (deEsserDetector.process (0, 0.5f * (mainIn.getSample (0, i) + mainIn.getSample (1, i))));
deEssEnv = 0.99f * deEssEnv + 0.01f * sib;
float cut = juce::jlimit (-10.0f, 0.0f, -deEss * deEssEnv * 90.0f);
for (int c = 0; c < 2; ++c)
{
deEsserBell[c].set (juce::IIRCoefficients::makePeakFilter (sr, 6800.0, 2.2, vox::dbToGain (cut)));
float x = highShelf[c].process (c, deEsserBell[c].process (c, soothBell[c].process (c, hpf[c].process (c, mainIn.getSample (c, i)))));
mainIn.setSample (c, i, x);
}
}
ledSooth = juce::jlimit (0.0f, 1.0f, sooth * vuIn * 3.0f);
ledDeEss = juce::jlimit (0.0f, 1.0f, deEssEnv * 18.0f);
// 4. Preamp Drive limpio (ganancia unitaria)
juce::dsp::AudioBlock<float> rawBlock (mainIn);
int osIdx = juce::jlimit (0, 3, (int) apvts.getRawParameterValue ("osMode")->load());
float driveAmt = apvts.getRawParameterValue ("preDrive")->load() * 0.01f;
if (driveAmt > 0.01f)
{
float drive = 1.0f + driveAmt * 1.6f;
float normF = 1.0f / std::tanh (drive);
auto osBlock = oversampler.os[osIdx]->processSamplesUp (rawBlock);
for (size_t c = 0; c < osBlock.getNumChannels(); ++c)
{
auto* ptr = osBlock.getChannelPointer (c);
for (size_t i = 0; i < osBlock.getNumSamples(); ++i)
ptr[i] = std::tanh (ptr[i] * drive) * normF;
}
oversampler.os[osIdx]->processSamplesDown (rawBlock);
}
ledPreamp = juce::jlimit (0.0f, 1.0f, mainIn.getMagnitude (0, 0, numSamples) * (1.2f + driveAmt));
// 5. FET + Optical Comp
float peakRed = apvts.getRawParameterValue ("compPeak")->load() * 0.01f;
float makeup  = vox::dbToGain (apvts.getRawParameterValue ("compGain")->load());
float thresh  = juce::jmap (peakRed, 0.0f, 1.0f, 0.85f, 0.08f);
float att = vox::timeCoef (0.012f, sr), rel = vox::timeCoef (0.190f, sr), maxGr = 0.0f;
for (int i = 0; i < numSamples; ++i)
{
float det = std::max (std::abs (mainIn.getSample (0, i)), std::abs (mainIn.getSample (1, i)));
optoEnv = (det > optoEnv) ? (att * optoEnv + (1.0f - att) * det) : (rel * optoEnv + (1.0f - rel) * det);
float gr = (optoEnv > thresh && peakRed > 0.005f) ? std::pow (optoEnv / thresh, -0.50f) : 1.0f;
maxGr = std::max (maxGr, 1.0f - gr);
for (int c = 0; c < 2; ++c) mainIn.setSample (c, i, mainIn.getSample (c, i) * gr * makeup);
}
vuGr = maxGr;
ledComp = juce::jlimit (0.0f, 1.0f, maxGr * 3.5f + vuIn * 0.8f);
// 6. Parallel Sends (Chorus, Delay, Reverb)
float parSnd = apvts.getRawParameterValue ("parSend")->load() * 0.01f;
float chMix  = apvts.getRawParameterValue ("chorusMix")->load() * 0.01f;
float dMix   = apvts.getRawParameterValue ("delayMix")->load() * 0.01f;
float rMix   = apvts.getRawParameterValue ("revMix")->load() * 0.01f;
if (chMix > 0.005f) { chorus.setMix (chMix * 0.65f); juce::dsp::ProcessContextReplacing ctx (rawBlock); chorus.process (ctx); }
float dTime = apvts.getRawParameterValue ("delayTime")->load(), dFb = apvts.getRawParameterValue ("delayFb")->load() * 0.01f;
for (int i = 0; i < numSamples; ++i) { float l = mainIn.getSample (0, i), r = mainIn.getSample (1, i); delay.process (l, r, dTime, dFb, 0.6f, dMix); mainIn.setSample (0, i, l); mainIn.setSample (1, i, r); }
if (rMix > 0.005f)
{
juce::dsp::Reverb::Parameters rp; rp.roomSize = apvts.getRawParameterValue ("revSize")->load() * 0.01f; rp.damping = apvts.getRawParameterValue ("revDamp")->load() * 0.01f;
rp.wetLevel = rMix * 0.50f; rp.dryLevel = 1.0f; rp.width = 0.92f;
reverb.setParameters (rp); juce::dsp::ProcessContextReplacing rCtx (rawBlock); reverb.process (rCtx);
}
float postLvl = mainIn.getMagnitude (0, 0, numSamples);
ledParComp = juce::jlimit (0.0f, 1.0f, parSnd * postLvl * 2.5f);
ledChorus  = juce::jlimit (0.0f, 1.0f, chMix * postLvl * 2.5f);
ledDelay   = juce::jlimit (0.0f, 1.0f, dMix * postLvl * 2.5f);
ledReverb  = juce::jlimit (0.0f, 1.0f, rMix * postLvl * 2.5f);
// 7. Wet/Dry alineado + Output Trim + Soft Limiter
float wet = apvts.getRawParameterValue ("mix")->load() * 0.01f;
float trim = vox::dbToGain (apvts.getRawParameterValue ("outTrim")->load());
for (int i = 0; i < numSamples; ++i)
{
for (int c = 0; c < 2; ++c)
{
float outS = (alignedDry.getSample (c, i) * (1.0f - wet) + mainIn.getSample (c, i) * wet) * trim;
if (std::abs (outS) > 0.88f)
outS = std::copysign (0.88f + 0.11f * std::tanh ((std::abs (outS) - 0.88f) / 0.11f), outS);
mainOut.setSample (c, i, outS);
}
}
vuOut = mainOut.getMagnitude (0, 0, numSamples);
for (size_t b = 0; b < 64; ++b)
specBands[b] = 0.78f * specBands[b] + 0.22f * juce::jlimit (0.0f, 1.0f, vuOut * (1.4f - (float) b * 0.014f) * (0.7f + 0.3f * std::sin ((float) b * 0.45f + vuOut * 12.0f)));
}
void VoxAIAudioProcessor::startListening() { if (! isThreadRunning()) { capPos = 0; listenProgress.store (0.0f); listenState.store (1); } }
void VoxAIAudioProcessor::run()
{
float rms = 0.0f; for (float s : capVoice) rms += s * s; rms = std::sqrt (rms / (float) juce::jmax ((size_t) 1, capVoice.size()));
analysisResult = (rms < 0.04f) ? std::vector<std::pair<juce::String, float>> { {"compPeak", 42.0f}, {"preDrive", 15.0f}, {"airGain", 3.0f}, {"deEss", 30.0f}, {"revMix", 16.0f} }
: std::vector<std::pair<juce::String, float>> { {"compPeak", 28.0f}, {"preDrive", 8.0f},  {"airGain", 2.0f}, {"deEss", 25.0f}, {"revMix", 12.0f} };
triggerAsyncUpdate();
}
void VoxAIAudioProcessor::handleAsyncUpdate() { for (auto& kv : analysisResult) if (auto* p = apvts.getParameter (kv.first)) p->setValueNotifyingHost (p->convertTo0to1 (kv.second)); if (auto* lp = apvts.getParameter ("aiListen")) lp->setValueNotifyingHost (0.0f); listenState.store (0); listenProgress.store (0.0f); }
void VoxAIAudioProcessor::applyStylePreset (int s)
{
auto sp = [this](const char* id, float v) { if (auto* p = apvts.getParameter (id)) p->setValueNotifyingHost (p->convertTo0to1 (v)); };
if (s == 0) { sp ("preDrive", 12); sp ("airGain", 2.5f); sp ("compPeak", 32); sp ("chorusMix", 12); sp ("delayMix", 12); sp ("revMix", 16); }
else if (s == 1) { sp ("preDrive", 20); sp ("airGain", 3.5f); sp ("compPeak", 45); sp ("chorusMix", 18); sp ("delayMix", 20); sp ("revMix", 18); }
else if (s == 2) { sp ("preDrive", 8);  sp ("airGain", 1.5f); sp ("compPeak", 38); sp ("chorusMix", 0);  sp ("delayMix", 0);  sp ("revMix", 5); }
}
void VoxAIAudioProcessor::getStateInformation (juce::MemoryBlock& d) { if (auto xml = apvts.copyState().createXml()) copyXmlToBinary (*xml, d); }
void VoxAIAudioProcessor::setStateInformation (const void* d, int s) { if (auto xml = getXmlFromBinary (d, s)) if (xml->hasTagName (apvts.state.getType())) apvts.replaceState (juce::ValueTree::fromXml (*xml)); }
juce::AudioProcessorEditor* VoxAIAudioProcessor::createEditor() { return new VoxAIAudioProcessorEditor (*this); }
juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter() { return new VoxAIAudioProcessor(); }
'''
FILES["Source/PluginEditor.h"] = r'''#pragma once
#include "PluginProcessor.h"
#include "BinaryData.h"


class StudioKnobLNF : public juce::LookAndFeel_V4
{
public:
    void drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height, float sliderPos, float rotaryStartAngle, float rotaryEndAngle, juce::Slider& s) override
    {
        float r = (float) juce::jmin (width, height) * 0.5f - 2.0f;
        float cx = (float) x + width * 0.5f, cy = (float) y + height * 0.5f;
        float angle = rotaryStartAngle + sliderPos * (rotaryEndAngle - rotaryStartAngle);
        juce::Colour accent = s.findColour (juce::Slider::rotarySliderFillColourId);


        g.setColour (juce::Colours::black.withAlpha (0.78f));
        g.fillEllipse (cx - r + 1.5f, cy - r + 2.5f, r * 2.0f, r * 2.0f);


        juce::ColourGradient body (juce::Colour (0xff636e7e), cx - r * 0.55f, cy - r * 0.55f, juce::Colour (0xff171b22), cx + r * 0.75f, cy + r * 0.75f, true);
        g.setGradientFill (body);
        g.fillEllipse (cx - r, cy - r, r * 2.0f, r * 2.0f);


        float innerR = r * 0.74f;
        juce::ColourGradient cap (juce::Colour (0xff3c4452), cx - innerR * 0.4f, cy - innerR * 0.4f, juce::Colour (0xff1e232c), cx + innerR * 0.6f, cy + innerR * 0.6f, true);
        g.setGradientFill (cap);
        g.fillEllipse (cx - innerR, cy - innerR, innerR * 2.0f, innerR * 2.0f);
        g.setColour (juce::Colour (0x66ffffff));
        g.drawEllipse (cx - innerR, cy - innerR, innerR * 2.0f, innerR * 2.0f, 0.8f);


        juce::Path arc;
        arc.addCentredArc (cx, cy, r + 1.1f, r + 1.1f, 0.0f, rotaryStartAngle, angle, true);
        g.setColour (accent.withAlpha (0.92f));
        g.strokePath (arc, juce::PathStrokeType (1.8f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));


        juce::Path ptr;
        ptr.addRoundedRectangle (-1.2f, -r + 2.0f, 2.4f, r * 0.62f, 1.1f);
        ptr.applyTransform (juce::AffineTransform::rotation (angle).translated (cx, cy));
        g.setColour (accent);
        g.fillPath (ptr);
    }
};


class VoxAIAudioProcessorEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit VoxAIAudioProcessorEditor (VoxAIAudioProcessor&);
    ~VoxAIAudioProcessorEditor() override;
    void paint (juce::Graphics&) override;
    void resized() override;
private:
    void timerCallback() override;
    void initKnob (juce::Slider& s, juce::Colour c = juce::Colour (0xff00e5ff));


    VoxAIAudioProcessor& processorRef;
    StudioKnobLNF lnf;
    juce::Image chassisImg;


    juce::TextButton aiListenBtn { "" }, autoGainBtn { "" }, autoSnapBtn { "" }, bypassBtn { "" }, sidechainBtn { "" };
    juce::ComboBox styleBox, osBox;


    juce::Slider aiIntKnob, outTrimKnob;
    juce::Slider tuneCenterKnob, tuneDriftKnob, formantKnob;
    juce::Slider gateThreshKnob, gateRedKnob, inGainKnob, hpfKnob, driveKnob, soothKnob, fetAtkKnob, fetRelKnob, optoPeakKnob, optoGainKnob, deEssKnob, airKnob;
    juce::Slider parSendKnob, chorusKnob, delayTimeKnob, delayFbKnob, delayMixKnob, revSizeKnob, revDampKnob, revMixKnob, mixKnob;


    using SliderAtt = juce::AudioProcessorValueTreeState::SliderAttachment;
    using ButtonAtt = juce::AudioProcessorValueTreeState::ButtonAttachment;
    using ComboAtt  = juce::AudioProcessorValueTreeState::ComboBoxAttachment;


    std::unique_ptr<ButtonAtt> aiListenAtt, autoGainAtt, autoSnapAtt, bypassAtt, sidechainAtt;
    std::unique_ptr<ComboAtt> styleAtt, osAtt;
    std::unique_ptr<SliderAtt> aiIntAtt, outTrimAtt, tuneCenterAtt, tuneDriftAtt, formantAtt;
    std::unique_ptr<SliderAtt> gateThreshAtt, gateRedAtt, inGainAtt, hpfAtt, driveAtt, soothAtt, fetAtkAtt, fetRelAtt, optoPeakAtt, optoGainAtt, deEssAtt, airAtt;
    std::unique_ptr<SliderAtt> parSendAtt, chorusAtt, delayTimeAtt, delayFbAtt, delayMixAtt, revSizeAtt, revDampAtt, revMixAtt, mixAtt;


    float animVuIn = 0.0f, animVuOut = 0.0f, animGr = 0.0f, radarAngle = 0.0f;
    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessorEditor)
};

'''

FILES["Source/PluginEditor.cpp"] = r'''#include "PluginEditor.h"


VoxAIAudioProcessorEditor::VoxAIAudioProcessorEditor (VoxAIAudioProcessor& p) : AudioProcessorEditor (&p), processorRef (p)
{
    setLookAndFeel (&lnf);
    chassisImg = juce::ImageCache::getFromMemory (BinaryData::chassis_png, BinaryData::chassis_pngSize);


    auto setupOverlayBtn = [this](juce::TextButton& b)
    {
        b.setClickingTogglesState (true);
        b.setColour (juce::TextButton::buttonColourId, juce::Colours::transparentBlack);
        b.setColour (juce::TextButton::buttonOnColourId, juce::Colour (0x4400e5ff));
        addAndMakeVisible (b);
    };
    setupOverlayBtn (aiListenBtn); setupOverlayBtn (autoGainBtn); setupOverlayBtn (autoSnapBtn); setupOverlayBtn (bypassBtn); setupOverlayBtn (sidechainBtn);


    styleBox.addItemList ({ "POP / MODERN", "URBAN / TRAP", "PODCAST / VOICE" }, 1);
    styleBox.setColour (juce::ComboBox::backgroundColourId, juce::Colour (0xee0d141f));
    styleBox.setColour (juce::ComboBox::textColourId, juce::Colour (0xff00e5ff));
    styleBox.setColour (juce::ComboBox::outlineColourId, juce::Colour (0x8800e5ff));
    styleBox.onChange = [this] { processorRef.applyStylePreset (styleBox.getSelectedId() - 1); };
    addAndMakeVisible (styleBox);


    osBox.addItemList ({ "2x", "4x", "8x", "16x" }, 1);
    osBox.setColour (juce::ComboBox::backgroundColourId, juce::Colour (0xee141922));
    osBox.setColour (juce::ComboBox::textColourId, juce::Colours::white);
    addAndMakeVisible (osBox);


    juce::Colour cCyan (0xff00e5ff), cAmber (0xffffa62b), cSilver (0xffd8e2f0);
    initKnob (aiIntKnob, cCyan); initKnob (outTrimKnob, cCyan);
    initKnob (tuneCenterKnob, cCyan); initKnob (tuneDriftKnob, cCyan); initKnob (formantKnob, cCyan);
    initKnob (gateThreshKnob, cSilver); initKnob (gateRedKnob, cSilver); initKnob (inGainKnob, cSilver); initKnob (hpfKnob, cSilver); initKnob (driveKnob, cAmber);
    initKnob (soothKnob, cCyan); initKnob (fetAtkKnob, cSilver); initKnob (fetRelKnob, cSilver); initKnob (optoPeakKnob, cAmber); initKnob (optoGainKnob, cAmber);
    initKnob (deEssKnob, cCyan); initKnob (airKnob, cCyan);
    initKnob (parSendKnob, cAmber); initKnob (chorusKnob, cCyan); initKnob (delayTimeKnob, cSilver); initKnob (delayFbKnob, cSilver); initKnob (delayMixKnob, cCyan);
    initKnob (revSizeKnob, cSilver); initKnob (revDampKnob, cSilver); initKnob (revMixKnob, cCyan); initKnob (mixKnob, cCyan);


    aiListenAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "aiListen", aiListenBtn);
    autoGainAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "autoGain", autoGainBtn);
    autoSnapAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "autoSnap", autoSnapBtn);
    bypassAtt   = std::make_unique<ButtonAtt> (processorRef.apvts, "bypass", bypassBtn);
    sidechainAtt= std::make_unique<ButtonAtt> (processorRef.apvts, "scEnable", sidechainBtn);
    styleAtt    = std::make_unique<ComboAtt>  (processorRef.apvts, "aiStyle", styleBox);
    osAtt       = std::make_unique<ComboAtt>  (processorRef.apvts, "osMode", osBox);


    aiIntAtt      = std::make_unique<SliderAtt> (processorRef.apvts, "aiInt", aiIntKnob);
    outTrimAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "outTrim", outTrimKnob);
    tuneCenterAtt = std::make_unique<SliderAtt> (processorRef.apvts, "tuneCenter", tuneCenterKnob);
    tuneDriftAtt  = std::make_unique<SliderAtt> (processorRef.apvts, "tuneDrift", tuneDriftKnob);
    formantAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "formant", formantKnob);
    gateThreshAtt = std::make_unique<SliderAtt> (processorRef.apvts, "gateThresh", gateThreshKnob);
    gateRedAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "gateRed", gateRedKnob);
    inGainAtt     = std::make_unique<SliderAtt> (processorRef.apvts, "inGain", inGainKnob);
    hpfAtt        = std::make_unique<SliderAtt> (processorRef.apvts, "hpfFreq", hpfKnob);
    driveAtt      = std::make_unique<SliderAtt> (processorRef.apvts, "preDrive", driveKnob);
    soothAtt      = std::make_unique<SliderAtt> (processorRef.apvts, "soothDepth", soothKnob);
    fetAtkAtt     = std::make_unique<SliderAtt> (processorRef.apvts, "fetAtk", fetAtkKnob);
    fetRelAtt     = std::make_unique<SliderAtt> (processorRef.apvts, "fetRel", fetRelKnob);
    optoPeakAtt   = std::make_unique<SliderAtt> (processorRef.apvts, "compPeak", optoPeakKnob);
    optoGainAtt   = std::make_unique<SliderAtt> (processorRef.apvts, "compGain", optoGainKnob);
    deEssAtt      = std::make_unique<SliderAtt> (processorRef.apvts, "deEss", deEssKnob);
    airAtt        = std::make_unique<SliderAtt> (processorRef.apvts, "airGain", airKnob);
    parSendAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "parSend", parSendKnob);
    chorusAtt     = std::make_unique<SliderAtt> (processorRef.apvts, "chorusMix", chorusKnob);
    delayTimeAtt  = std::make_unique<SliderAtt> (processorRef.apvts, "delayTime", delayTimeKnob);
    delayFbAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "delayFb", delayFbKnob);
    delayMixAtt   = std::make_unique<SliderAtt> (processorRef.apvts, "delayMix", delayMixKnob);
    revSizeAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "revSize", revSizeKnob);
    revDampAtt    = std::make_unique<SliderAtt> (processorRef.apvts, "revDamp", revDampKnob);
    revMixAtt     = std::make_unique<SliderAtt> (processorRef.apvts, "revMix", revMixKnob);
    mixAtt        = std::make_unique<SliderAtt> (processorRef.apvts, "mix", mixKnob);


    setSize (1120, 630);
    startTimerHz (30);
}


VoxAIAudioProcessorEditor::~VoxAIAudioProcessorEditor() { setLookAndFeel (nullptr); }
void VoxAIAudioProcessorEditor::initKnob (juce::Slider& s, juce::Colour c)
{
    s.setSliderStyle (juce::Slider::RotaryHorizontalVerticalDrag);
    s.setTextBoxStyle (juce::Slider::NoTextBox, false, 0, 0);
    s.setColour (juce::Slider::rotarySliderFillColourId, c);
    addAndMakeVisible (s);
}



void VoxAIAudioProcessorEditor::timerCallback()
{
animVuIn  = 0.72f * animVuIn  + 0.28f * processorRef.vuIn;
animVuOut = 0.72f * animVuOut + 0.28f * processorRef.vuOut;
animGr    = 0.72f * animGr    + 0.28f * processorRef.vuGr;
radarAngle += 0.14f;
repaint();
}
void VoxAIAudioProcessorEditor::paint (juce::Graphics& g)
{
if (chassisImg.isValid())
g.drawImage (chassisImg, getLocalBounds().toFloat());
else
g.fillAll (juce::Colour (0xff141820));
juce::Colour cBlue (0xff00e5ff), cAmber (0xffffa62b);
// 1. Luces LED vivas en cada modulo
auto drawLed = [&](float x, float y, float level, juce::Colour col)
{
g.setColour (juce::Colour (0xff0b0f14));
g.fillEllipse (x - 4.5f, y - 4.5f, 9.0f, 9.0f);
if (level > 0.02f)
{
float a = juce::jlimit (0.30f, 1.0f, level);
g.setColour (col.withAlpha (a * 0.45f));
g.fillEllipse (x - 8.5f, y - 8.5f, 17.0f, 17.0f);
g.setColour (col.withAlpha (a));
g.fillEllipse (x - 3.5f, y - 3.5f, 7.0f, 7.0f);
}
};
drawLed (274, 326, processorRef.ledGate,    cBlue);
drawLed (372, 326, processorRef.ledPreamp,  cBlue);
drawLed (492, 326, processorRef.ledSooth,   cBlue);
drawLed (612, 326, processorRef.ledComp,    cBlue);
drawLed (712, 326, processorRef.ledComp,    cBlue);
drawLed (846, 326, processorRef.ledDeEss,   cBlue);
drawLed (220, 482, processorRef.ledParComp, cAmber);
drawLed (454, 482, processorRef.ledChorus,  cBlue);
drawLed (696, 482, processorRef.ledDelay,   cBlue);
drawLed (932, 482, processorRef.ledReverb,  cBlue);
// 2. Puas / Agujas analogicas en tiempo real (FET Comp + Optical Comp)
auto drawMeterNeedle = [&](float x, float y, float w, float h, float val)
{
g.setColour (juce::Colour (0xffe8e2d0));
g.fillRoundedRectangle (x, y, w, h, 3.0f);
g.setColour (juce::Colour (0xff2b303a));
g.drawRoundedRectangle (x, y, w, h, 3.0f, 1.0f);
float cx = x + w * 0.5f, cy = y + h + 3.0f;
float ang = juce::jmap (juce::jlimit (0.0f, 1.0f, val), 0.0f, 1.0f, -0.52f, 0.52f);
g.setColour (juce::Colour (0xffd90429));
g.drawLine (cx, cy - 2.0f, cx + std::sin (ang) * (h * 0.85f), cy - std::cos (ang) * (h * 0.85f), 1.8f);
};
drawMeterNeedle (636, 344, 44, 21, animGr * 2.4f);
drawMeterNeedle (774, 344, 46, 21, animGr * 2.8f);
// 3. Medidores LED superiores (IN / GR / OUT)
auto drawLedBar = [&](float x, float y, float w, float val, juce::Colour col)
{
g.setColour (juce::Colour (0xff0a0d12));
g.fillRect (x, y, w, 6.0f);
int segs = 20;
int active = juce::roundToInt (juce::jlimit (0.0f, 1.0f, val) * segs);
for (int i = 0; i < segs; ++i)
{
g.setColour (i < active ? col : juce::Colour (0x1fffffff));
g.fillRect (x + i * (w / segs), y, (w / segs) - 1.5f, 6.0f);
}
};
drawLedBar (885, 80,  148, animVuIn,  cBlue);
drawLedBar (885, 94,  148, animGr,    cAmber);
drawLedBar (885, 108, 148, animVuOut, cBlue);
// 4. Pantalla Spectral EQ en vivo
juce::Path specPath;
for (int i = 0; i < 64; ++i)
{
float sx = 46.0f + i * (202.0f / 63.0f);
float sy = 435.0f - processorRef.specBands[(size_t) i] * 70.0f;
if (i == 0) specPath.startNewSubPath (sx, sy); else specPath.lineTo (sx, sy);
}
g.setColour (cBlue.withAlpha (0.90f));
g.strokePath (specPath, juce::PathStrokeType (1.8f));
// 5. Pitch Blob Editor (Melodyne) en vivo
if (processorRef.pitch.isVoiced.load())
{
float midi = processorRef.pitch.currentTarget.load();
float normY = juce::jlimit (0.0f, 1.0f, (midi - 48.0f) / 36.0f);
float by = 268.0f - normY * 88.0f;
g.setColour (cAmber.withAlpha (0.88f));
g.fillRoundedRectangle (350.0f, by, 142.0f, 10.0f, 3.0f);
g.setColour (juce::Colours::white);
g.drawLine (350.0f, by + 5.0f, 492.0f, by + 5.0f, 1.2f);
}
// 6. Redondo giratorio animado cuando se presiona AI LISTEN
if (processorRef.getListenState() == 1)
{
g.setColour (juce::Colour (0xd4070b12));
g.fillAll();
float cx = getWidth() * 0.5f, cy = getHeight() * 0.5f;
for (int r = 0; r < 3; ++r)
{
float rad = 64.0f + r * 22.0f;
juce::Path arc;
float startA = radarAngle * (r % 2 == 0 ? 1.0f : -1.3f) + r * 1.1f;
arc.addCentredArc (cx, cy, rad, rad, 0.0f, startA, startA + 3.8f, true);
g.setColour (cBlue.withAlpha (0.88f - r * 0.22f));
g.strokePath (arc, juce::PathStrokeType (3.4f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
}
int pct = juce::roundToInt (processorRef.getListenProgress() * 100.0f);
g.setColour (juce::Colours::white);
g.setFont (juce::FontOptions (20.0f, juce::Font::bold));
g.drawText ("ESCUCHANDO VOZ...", (int) (cx - 170), (int) (cy - 22), 340, 26, juce::Justification::centred);in
g.setColour (cBlue);
g.setFont (juce::FontOptions (14.0f, juce::Font::bold));
g.drawText ("ANALIZANDO CON IA  " + juce::String (pct) + "%", (int) (cx - 170), (int) (cy + 8), 340, 22, juce::Justification::centred);
}
}
void VoxAIAudioProcessorEditor::resized()
{
// Cabecera centrada
aiListenBtn.setBounds  (84,  69, 145, 50);
aiIntKnob.setBounds    (294, 60, 60, 60);
styleBox.setBounds     (442, 69, 168, 50);
outTrimKnob.setBounds  (675, 60, 60, 60);
autoGainBtn.setBounds  (812, 70, 32, 30);
// Modulo Melodyne centrado
tuneCenterKnob.setBounds (908, 188, 38, 38);
tuneDriftKnob.setBounds  (972, 188, 38, 38);
formantKnob.setBounds    (908, 234, 38, 38);
autoSnapBtn.setBounds    (972, 234, 38, 38);
// 1. Gate / De-Noise centrado
gateThreshKnob.setBounds (272, 344, 36, 36);
gateRedKnob.setBounds    (318, 344, 36, 36);
// 2. Preamp Drive centrado
inGainKnob.setBounds     (386, 344, 35, 35);
hpfKnob.setBounds        (440, 344, 35, 35);
driveKnob.setBounds      (386, 404, 35, 35);
// 3. Reso-Soothe centrado
soothKnob.setBounds      (504, 344, 35, 35);
// 6. FET Comp centrado
fetAtkKnob.setBounds     (642, 374, 35, 35);
fetRelKnob.setBounds     (642, 412, 35, 35);
// 6. Optical Comp centrado
optoPeakKnob.setBounds   (740, 344, 36, 36);
optoGainKnob.setBounds   (740, 404, 36, 36);
// 7. Smart De-Esser + Air centrado
deEssKnob.setBounds      (872, 344, 35, 35);
airKnob.setBounds        (978, 404, 35, 35);
// Buses Paralelos Inferiores centrados
parSendKnob.setBounds    (208, 504, 36, 36);
chorusKnob.setBounds     (444, 504, 36, 36);
delayTimeKnob.setBounds  (524, 504, 35, 35);
delayFbKnob.setBounds    (565, 504, 35, 35);
delayMixKnob.setBounds   (684, 504, 36, 36);
revSizeKnob.setBounds    (764, 504, 35, 35);
revDampKnob.setBounds    (818, 504, 35, 35);
revMixKnob.setBounds     (926, 504, 36, 36);
// Barra inferior centrada
bypassBtn.setBounds      (40,  568, 62, 22);
osBox.setBounds          (116, 568, 70, 22);
mixKnob.setBounds        (258, 566, 24, 24);
sidechainBtn.setBounds   (304, 568, 66, 22);
}
'''
def main():
    for path, content in FILES.items():
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content.lstrip("\n"))
        print("[OK]", path)

main()

