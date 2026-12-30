#!/usr/bin/env python3
# VOX-AI (Iver Chambi) - Edicion Completa Pro (Parte 1/2)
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
project(VOXAI VERSION 2.0.0 LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

include(FetchContent)
FetchContent_Declare(JUCE
    GIT_REPOSITORY https://github.com/juce-framework/JUCE.git
    GIT_TAG 8.0.8
    GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(JUCE)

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
target_link_libraries(VOXAI PRIVATE juce::juce_audio_utils juce::juce_dsp PUBLIC juce::juce_recommended_config_flags juce::juce_recommended_lto_flags juce::juce_recommended_warning_flags)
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
struct AutoGain
{
    float inPow = 0, outPow = 0, gain = 1;
    static float power (const juce::dsp::AudioBlock<float>& b)
    {
        double s = 0;
        for (size_t c = 0; c < b.getNumChannels(); ++c)
            for (size_t i = 0; i < b.getNumSamples(); ++i)
                s += (double) b.getChannelPointer (c)[i] * b.getChannelPointer (c)[i];
        return (float) (s / (double) juce::jmax ((size_t) 1, b.getNumChannels() * b.getNumSamples()));
    }
    void apply (float in, juce::dsp::AudioBlock<float>& out, double sr, bool enabled)
    {
        float a = timeCoef (0.35f, sr / (double) juce::jmax ((size_t) 1, out.getNumSamples()));
        float o = power (out);
        if (in > 1.0e-6f) { inPow = a * inPow + (1.0f - a) * in; outPow = a * outPow + (1.0f - a) * o; }
        float target = (enabled && outPow > 1.0e-9f) ? juce::jlimit (0.35f, 2.2f, std::sqrt (inPow / outPow)) : 1.0f;
        float start = gain; gain += (target - gain) * (1.0f - a);
        float step = (gain - start) / (float) juce::jmax ((size_t) 1, out.getNumSamples());
        for (size_t c = 0; c < out.getNumChannels(); ++c)
            for (size_t i = 0; i < out.getNumSamples(); ++i)
                out.getChannelPointer (c)[i] *= start + step * (float) i;
    }
    void reset() { inPow = outPow = 0; gain = 1; }
};

class PitchEngine
{
public:
    struct Settings { float center = 0.5f, formant = 0.0f; int root = 0; bool minor = true; };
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
        if (mix <= 0.001f || buf[0].empty()) return;
        int sz = (int) buf[0].size();
        int dL = juce::jlimit (1, sz - 2, (int) (timeMs * 0.001f * (float) sampleRate));
        int dR = juce::jlimit (1, sz - 2, (int) (timeMs * 1.333f * 0.001f * (float) sampleRate));
        float rL = buf[0][(size_t) ((writeIdx - dL + sz) % sz)];
        float rR = buf[1][(size_t) ((writeIdx - dR + sz) % sz)];
        float damp = juce::jlimit (0.1f, 0.92f, 0.25f + tone * 0.65f);
        lpL += damp * (rL - lpL);
        lpR += damp * (rR - lpR);
        float fb = juce::jlimit (0.0f, 0.78f, feedback);
        buf[0][(size_t) writeIdx] = l + lpR * fb;
        buf[1][(size_t) writeIdx] = r + lpL * fb;
        writeIdx = (writeIdx + 1) % sz;
        l += lpL * mix * 0.65f;
        r += lpR * mix * 0.65f;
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
    float vuIn = 0.0f, vuOut = 0.0f, vuGr = 0.0f;
    std::array<float, 128> scopeWave {};
    std::atomic<int> scopePos { 0 };

private:
    juce::AudioProcessorValueTreeState::ParameterLayout createParameterLayout();
    void run() override;
    void handleAsyncUpdate() override;

    juce::AudioBuffer<float> dry, fxBuf;
    vox::OverSampler oversampler;
    vox::AutoGain autoGain;
    vox::Biquad hpf[2], lowShelf[2], highShelf[2], deEsserBell[2];
    vox::BandPass deEsserDetector;
    vox::StereoDelay delay;
    juce::dsp::Chorus<float> chorus;
    juce::dsp::Reverb reverb;
    float compEnv = 0.0f, deEssEnv = 0.0f, duckEnv = 0.0f;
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
        while (nextSynth < (double) writePos - latency)
        {
            renderGrain (std::pow (2.0f, s.formant / 12.0f));
            nextSynth += juce::jlimit (30.0, (double) maxPeriod, (double) period / juce::jlimit (0.5f, 2.0f, ratio));
        }
        size_t readIdx = (size_t) ((writePos - latency) & ringMask);
        float wNorm = juce::jmax (0.001f, norm[readIdx]);
        for (int c = 0; c < numCh; ++c) { buffer.setSample (c, i, out[c][readIdx] / wNorm); out[c][readIdx] = 0.0f; }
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
    int halfWin = juce::jlimit (32, 512, juce::roundToInt (period));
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
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("autoGain",  "Auto Gain",   true));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("outTrim",   "Output",     -24.0f, 18.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("scEnable",  "Sidechain",   false));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("scDuck",    "SC Duck",     0.0f, 100.0f, 30.0f));

    p.push_back (std::make_unique<juce::AudioParameterBool>  ("aiListen",  "AI Listen",   false));
    p.push_back (std::make_unique<juce::AudioParameterChoice>("aiStyle",   "AI Style",    juce::StringArray { "Pop Modern", "Trap / Urban", "R&B Warm", "Rock Grit" }, 0));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("tuneCenter","Tune Speed",  0.0f, 100.0f, 55.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("formant",   "Formant",    -12.0f, 12.0f, 0.0f));
    p.push_back (std::make_unique<juce::AudioParameterChoice>("scaleRoot", "Key",         juce::StringArray { "C","C#","D","D#","E","F","F#","G","G#","A","A#","B" }, 0));
    p.push_back (std::make_unique<juce::AudioParameterBool>  ("scaleMinor","Minor",       true));

    p.push_back (std::make_unique<juce::AudioParameterFloat> ("preDrive",  "Pre Drive",   0.0f, 100.0f, 12.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("hpfFreq",   "HPF",         20.0f, 250.0f, 80.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("lowGain",   "Low Warmth", -12.0f, 12.0f, 1.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("airGain",   "Air 12k",    -12.0f, 12.0f, 2.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("deEss",     "De-Esser",    0.0f, 100.0f, 25.0f));

    p.push_back (std::make_unique<juce::AudioParameterFloat> ("compPeak",  "Comp Peak",   0.0f, 100.0f, 35.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("compGain",  "Comp Gain",  -6.0f, 18.0f, 0.0f));

    p.push_back (std::make_unique<juce::AudioParameterFloat> ("chorusMix", "Doubler",     0.0f, 100.0f, 12.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayTime", "Delay Time", 60.0f, 900.0f, 280.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayFb",   "Delay FB",    0.0f, 85.0f, 28.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayTone", "Delay Tone",  0.0f, 100.0f, 55.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("delayMix",  "Delay Mix",   0.0f, 100.0f, 15.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("revSize",   "Rev Size",    0.0f, 100.0f, 45.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("revDamp",   "Rev Damp",    0.0f, 100.0f, 50.0f));
    p.push_back (std::make_unique<juce::AudioParameterFloat> ("revMix",    "Reverb Mix",  0.0f, 100.0f, 18.0f));
    return { p.begin(), p.end() };
}

juce::AudioProcessorParameter* VoxAIAudioProcessor::getBypassParameter() const { return apvts.getParameter ("bypass"); }
bool VoxAIAudioProcessor::isBusesLayoutSupported (const BusesLayout& l) const { return l.getMainOutputChannelSet() == juce::AudioChannelSet::stereo() && l.getMainInputChannelSet() == juce::AudioChannelSet::stereo(); }

void VoxAIAudioProcessor::prepareToPlay (double sr, int maxBlock)
{
    oversampler.prepare (maxBlock); pitch.prepare (sr); autoGain.reset(); delay.prepare (sr);
    dry.setSize (2, maxBlock); fxBuf.setSize (2, maxBlock);
    juce::dsp::ProcessSpec spec { sr, (juce::uint32) maxBlock, 2 };
    chorus.prepare (spec); chorus.setRate (0.85f); chorus.setDepth (0.22f); chorus.setCentreDelay (14.0f); chorus.setFeedback (0.08f);
    reverb.prepare (spec);
    for (int c = 0; c < 2; ++c) { hpf[c].reset(); lowShelf[c].reset(); highShelf[c].reset(); deEsserBell[c].reset(); }
    deEsserDetector.set (6800.0f, 2.5f, sr); deEsserDetector.reset();
    capVoice.assign ((size_t) (sr * 3.0), 0.0f); setLatencySamples (pitch.getLatency());
}

void VoxAIAudioProcessor::processBlock (juce::AudioBuffer<float>& buffer, juce::MidiBuffer&)
{
    juce::ScopedNoDenormals noDenormals;
    int numSamples = buffer.getNumSamples();
    if (numSamples == 0) return;
    auto mainIn = getBusBuffer (buffer, true, 0), mainOut = getBusBuffer (buffer, false, 0);
Usa el código con precaución.
vuIn = mainIn.getMagnitude (0, 0, numSamples);
if (apvts.getRawParameterValue ("bypass")->load() > 0.5f) { vuOut = vuIn; vuGr = 0.0f; return; }
dry.makeCopyOf (mainIn, true);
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
vox::PitchEngine::Settings ps { apvts.getRawParameterValue ("tuneCenter")->load() * 0.01f, apvts.getRawParameterValue ("formant")->load(), (int) apvts.getRawParameterValue ("scaleRoot")->load(), apvts.getRawParameterValue ("scaleMinor")->load() > 0.5f };
pitch.process (mainIn, ps);
double sr = getSampleRate();
float hpfV = apvts.getRawParameterValue ("hpfFreq")->load(), lowV = apvts.getRawParameterValue ("lowGain")->load(), airV = apvts.getRawParameterValue ("airGain")->load(), deEss = apvts.getRawParameterValue ("deEss")->load() * 0.01f;
for (int c = 0; c < 2; ++c) { hpf[c].set (juce::IIRCoefficients::makeHighPass (sr, hpfV)); lowShelf[c].set (juce::IIRCoefficients::makeLowShelf (sr, 180.0, 0.707, vox::dbToGain (lowV))); highShelf[c].set (juce::IIRCoefficients::makeHighShelf (sr, 11500.0, 0.707, vox::dbToGain (airV))); }
juce::dsp::AudioBlock rawBlock (mainIn);
float inPower = vox::AutoGain::power (rawBlock);
for (int i = 0; i < numSamples; ++i)
{
float sib = std::abs (deEsserDetector.process (0, 0.5f * (mainIn.getSample (0, i) + mainIn.getSample (1, i))));
deEssEnv = 0.99f * deEssEnv + 0.01f * sib;
float cut = juce::jlimit (-12.0f, 0.0f, -deEss * deEssEnv * 110.0f);
for (int c = 0; c < 2; ++c) { deEsserBell[c].set (juce::IIRCoefficients::makePeakFilter (sr, 6800.0, 2.2, vox::dbToGain (cut))); float x = highShelf[c].process (c, deEsserBell[c].process (c, lowShelf[c].process (c, hpf[c].process (c, mainIn.getSample (c, i))))); mainIn.setSample (c, i, x); }
}
// Saturacion limpia con ganancia unitaria calibrada (cero clipping)
int osIdx = juce::jlimit (0, 3, (int) apvts.getRawParameterValue ("osMode")->load());
float driveAmt = apvts.getRawParameterValue ("preDrive")->load() * 0.01f;
if (driveAmt > 0.005f)
{
float drive = 1.0f + driveAmt * 2.2f;
float normFactor = 1.0f / std::tanh (drive);
auto osBlock = oversampler.os[osIdx]->processSamplesUp (rawBlock);
for (size_t c = 0; c < osBlock.getNumChannels(); ++c)
{
auto* ptr = osBlock.getChannelPointer (c);
for (size_t i = 0; i < osBlock.getNumSamples(); ++i)
{
float x = juce::jlimit (-1.2f, 1.2f, ptr[i]) * drive;
ptr[i] = std::tanh (x + 0.06f * x * x) * normFactor * 0.92f;
}
}
oversampler.os[osIdx]->processSamplesDown (rawBlock);
}
// Compresor optico suave
float peakRed = apvts.getRawParameterValue ("compPeak")->load() * 0.01f, makeup = vox::dbToGain (apvts.getRawParameterValue ("compGain")->load());
float thresh = juce::jmap (peakRed, 0.0f, 1.0f, 0.85f, 0.08f), att = vox::timeCoef (0.012f, sr), rel = vox::timeCoef (0.200f, sr), maxGr = 0.0f;
for (int i = 0; i < numSamples; ++i)
{
float det = std::max (std::abs (mainIn.getSample (0, i)), std::abs (mainIn.getSample (1, i)));
compEnv = (det > compEnv) ? (att * compEnv + (1.0f - att) * det) : (rel * compEnv + (1.0f - rel) * det);
float gr = (compEnv > thresh && peakRed > 0.001f) ? std::pow (compEnv / thresh, -0.55f) : 1.0f;
maxGr = std::max (maxGr, 1.0f - gr);
for (int c = 0; c < 2; ++c) mainIn.setSample (c, i, mainIn.getSample (c, i) * gr * makeup);
}
vuGr = maxGr;
autoGain.apply (inPower, rawBlock, sr, apvts.getRawParameterValue ("autoGain")->load() > 0.5f);
// 1. Chorus / Doubler Estereo
float chMix = apvts.getRawParameterValue ("chorusMix")->load() * 0.01f;
if (chMix > 0.005f)
{
chorus.setMix (chMix * 0.7f);
juce::dsp::ProcessContextReplacing ctx (rawBlock);
chorus.process (ctx);
}
// 2. Delay Estereo
float dTime = apvts.getRawParameterValue ("delayTime")->load();
float dFb   = apvts.getRawParameterValue ("delayFb")->load() * 0.01f;
float dTone = apvts.getRawParameterValue ("delayTone")->load() * 0.01f;
float dMix  = apvts.getRawParameterValue ("delayMix")->load() * 0.01f;
for (int i = 0; i < numSamples; ++i)
{
float l = mainIn.getSample (0, i), r = mainIn.getSample (1, i);
delay.process (l, r, dTime, dFb, dTone, dMix);
mainIn.setSample (0, i, l); mainIn.setSample (1, i, r);
}
// 3. Reverb Vocal
float rMix = apvts.getRawParameterValue ("revMix")->load() * 0.01f;
if (rMix > 0.005f)
{
juce::dsp::Reverb::Parameters rp;
rp.roomSize = apvts.getRawParameterValue ("revSize")->load() * 0.01f;
rp.damping  = apvts.getRawParameterValue ("revDamp")->load() * 0.01f;
rp.wetLevel = rMix * 0.55f;
rp.dryLevel = 1.0f - (rMix * 0.15f);
rp.width    = 0.92f;
reverb.setParameters (rp);
juce::dsp::ProcessContextReplacing rCtx (rawBlock);
reverb.process (rCtx);
}
// Sidechain Ducking
if (apvts.getRawParameterValue ("scEnable")->load() > 0.5f && getBusCount (true) > 1 && getBus (true, 1)->isEnabled())
{
auto scBus = getBusBuffer (buffer, true, 1); float scAmt = apvts.getRawParameterValue ("scDuck")->load() * 0.01f;
for (int i = 0; i < numSamples; ++i) { duckEnv = 0.995f * duckEnv + 0.005f * (scBus.getNumChannels() > 0 ? std::abs (scBus.getSample (0, i)) : 0.0f); float dg = juce::jlimit (0.25f, 1.0f, 1.0f - (duckEnv * scAmt * 2.2f)); for (int c = 0; c < 2; ++c) mainIn.setSample (c, i, mainIn.getSample (c, i) * dg); }
}
// Wet/Dry + Output Trim + Soft Limiter transparente (evita cualquier distorsion)
float wet = apvts.getRawParameterValue ("mix")->load() * 0.01f, trim = vox::dbToGain (apvts.getRawParameterValue ("outTrim")->load());
for (int i = 0; i < numSamples; ++i)
{
for (int c = 0; c < 2; ++c)
{
float outS = (dry.getSample (c, i) * (1.0f - wet) + mainIn.getSample (c, i) * wet) * trim;
if (std::abs (outS) > 0.85f)
outS = std::copysign (0.85f + 0.14f * std::tanh ((std::abs (outS) - 0.85f) / 0.14f), outS);
mainOut.setSample (c, i, outS);
}
int sp = scopePos.load();
scopeWave[(size_t) (sp & 127)] = 0.5f * (mainOut.getSample (0, i) + mainOut.getSample (1, i));
scopePos.store (sp + 1);
}
vuOut = mainOut.getMagnitude (0, 0, numSamples);
}
void VoxAIAudioProcessor::startListening() { if (! isThreadRunning()) { capPos = 0; listenProgress.store (0.0f); listenState.store (1); } }
void VoxAIAudioProcessor::run()
{
float rms = 0.0f; for (float s : capVoice) rms += s * s; rms = std::sqrt (rms / (float) juce::jmax ((size_t) 1, capVoice.size()));
analysisResult = (rms < 0.04f) ? std::vector<std::pair<juce::String, float>> { {"compPeak", 48.0f}, {"preDrive", 18.0f}, {"airGain", 3.2f}, {"revMix", 20.0f} }
: std::vector<std::pair<juce::String, float>> { {"compPeak", 32.0f}, {"preDrive", 10.0f}, {"airGain", 2.0f}, {"revMix", 16.0f} };
triggerAsyncUpdate();
}
void VoxAIAudioProcessor::handleAsyncUpdate() { for (auto& kv : analysisResult) if (auto* p = apvts.getParameter (kv.first)) p->setValueNotifyingHost (p->convertTo0to1 (kv.second)); if (auto* lp = apvts.getParameter ("aiListen")) lp->setValueNotifyingHost (0.0f); listenState.store (0); listenProgress.store (0.0f); }
void VoxAIAudioProcessor::applyStylePreset (int s)
{
auto sp = [this](const char* id, float v) { if (auto* p = apvts.getParameter (id)) p->setValueNotifyingHost (p->convertTo0to1 (v)); };
if (s == 0) { sp ("preDrive", 12); sp ("airGain", 2.5f); sp ("compPeak", 35); sp ("tuneCenter", 55); sp ("chorusMix", 15); sp ("delayMix", 16); sp ("revMix", 20); }
else if (s == 1) { sp ("preDrive", 22); sp ("airGain", 3.5f); sp ("compPeak", 50); sp ("tuneCenter", 92); sp ("chorusMix", 22); sp ("delayMix", 24); sp ("revMix", 22); }
else if (s == 2) { sp ("preDrive", 16); sp ("lowGain", 2.2f); sp ("compPeak", 40); sp ("tuneCenter", 45); sp ("chorusMix", 25); sp ("delayMix", 18); sp ("revMix", 28); }
else if (s == 3) { sp ("preDrive", 35); sp ("airGain", 1.5f); sp ("compPeak", 55); sp ("tuneCenter", 15); sp ("chorusMix", 10); sp ("delayMix", 12); sp ("revMix", 15); }
}
void VoxAIAudioProcessor::getStateInformation (juce::MemoryBlock& d) { if (auto xml = apvts.copyState().createXml()) copyXmlToBinary (xml, d); }
void VoxAIAudioProcessor::setStateInformation (const void d, int s) { if (auto xml = getXmlFromBinary (d, s)) if (xml->hasTagName (apvts.state.getType())) apvts.replaceState (juce::ValueTree::fromXml (xml)); }
juce::AudioProcessorEditor VoxAIAudioProcessor::createEditor() { return new VoxAIAudioProcessorEditor (this); }
juce::AudioProcessor JUCE_CALLTYPE createPluginFilter() { return new VoxAIAudioProcessor(); }
'''
FILES["Source/PluginEditor.h"] = r'''#pragma once
#include "PluginProcessor.h"
class VoxLookAndFeel : public juce::LookAndFeel_V4
{
public:
void drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height, float sliderPos, float rotaryStartAngle, float rotaryEndAngle, juce::Slider&) override;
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
void setupKnob (juce::Slider& s, juce::Label& l, const juce::String& text, juce::Colour accent);
VoxAIAudioProcessor& processorRef;
VoxLookAndFeel lnf;
juce::TextButton bypassBtn { "BYPASS" }, autoGainBtn { "AUTO GAIN" }, sidechainBtn { "SIDECHAIN" }, aiListenBtn { "AI LISTEN" };
juce::ComboBox osBox, styleBox, keyBox;
juce::ToggleButton minorBtn { "Minor" };
juce::Slider mixKnob, trimKnob, tuneKnob, formantKnob, driveKnob, hpfKnob, lowKnob, airKnob, deEssKnob, compPeakKnob, compGainKnob;
juce::Slider chorusKnob, delayTimeKnob, delayFbKnob, delayToneKnob, delayMixKnob, revSizeKnob, revDampKnob, revMixKnob;
juce::Label mixLbl, trimLbl, tuneLbl, formantLbl, driveLbl, hpfLbl, lowLbl, airLbl, deEssLbl, compPeakLbl, compGainLbl;
juce::Label chorusLbl, delayTimeLbl, delayFbLbl, delayToneLbl, delayMixLbl, revSizeLbl, revDampLbl, revMixLbl;
using SliderAtt = juce::AudioProcessorValueTreeState::SliderAttachment;
using ButtonAtt = juce::AudioProcessorValueTreeState::ButtonAttachment;
using ComboAtt  = juce::AudioProcessorValueTreeState::ComboBoxAttachment;
std::unique_ptr<ButtonAtt> bypassAtt, autoGainAtt, sidechainAtt, aiListenAtt, minorAtt;
    std::unique_ptr<ComboAtt> osAtt, styleAtt, keyAtt;
    std::unique_ptr<SliderAtt> mixAtt, trimAtt, tuneAtt, formantAtt, driveAtt, hpfAtt, lowAtt, airAtt, deEssAtt, compPeakAtt, compGainAtt;
    std::unique_ptr<SliderAtt> chorusAtt, delayTimeAtt, delayFbAtt, delayToneAtt, delayMixAtt, revSizeAtt, revDampAtt, revMixAtt;
float animVuIn = 0.0f, animVuOut = 0.0f, animGr = 0.0f;
JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessorEditor)
};
'''
FILES["Source/PluginEditor.cpp"] = r'''#include "PluginEditor.h"
void VoxLookAndFeel::drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height, float sliderPos, float rotaryStartAngle, float rotaryEndAngle, juce::Slider& s)
{
float radius = (float) juce::jmin (width / 2, height / 2) - 5.0f, cx = (float) x + width * 0.5f, cy = (float) y + height * 0.5f;
float angle = rotaryStartAngle + sliderPos * (rotaryEndAngle - rotaryStartAngle);
juce::Colour accent = s.findColour (juce::Slider::rotarySliderFillColourId);
g.setColour (juce::Colours::black.withAlpha (0.6f)); g.fillEllipse (cx - radius + 2.0f, cy - radius + 4.0f, radius * 2.0f, radius * 2.0f);
juce::ColourGradient grad (juce::Colour (0xff3d4552), cx - radius * 0.5f, cy - radius * 0.5f, juce::Colour (0xff14171c), cx + radius * 0.8f, cy + radius * 0.8f, true);
g.setGradientFill (grad); g.fillEllipse (cx - radius, cy - radius, radius * 2.0f, radius * 2.0f);
g.setColour (accent.withAlpha (0.45f)); g.drawEllipse (cx - radius, cy - radius, radius * 2.0f, radius * 2.0f, 1.3f);
juce::Path bgArc; bgArc.addCentredArc (cx, cy, radius + 3.0f, radius + 3.0f, 0.0f, rotaryStartAngle, rotaryEndAngle, true);
g.setColour (juce::Colour (0xff252b36)); g.strokePath (bgArc, juce::PathStrokeType (2.4f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
juce::Path arc; arc.addCentredArc (cx, cy, radius + 3.0f, radius + 3.0f, 0.0f, rotaryStartAngle, angle, true);
g.setColour (accent); g.strokePath (arc, juce::PathStrokeType (2.4f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
juce::Path pointer; pointer.addRoundedRectangle (-1.6f, -radius + 3.0f, 3.2f, radius * 0.7f, 1.4f);
pointer.applyTransform (juce::AffineTransform::rotation (angle).translated (cx, cy));
g.setColour (juce::Colours::white); g.fillPath (pointer);
}
VoxAIAudioProcessorEditor::VoxAIAudioProcessorEditor (VoxAIAudioProcessor& p) : AudioProcessorEditor (&p), processorRef (p)
{
setLookAndFeel (&lnf);
auto setupBtn = [this](juce::TextButton& b, juce::Colour c) { b.setClickingTogglesState (true); b.setColour (juce::TextButton::buttonColourId, juce::Colour (0xff222730)); b.setColour (juce::TextButton::buttonOnColourId, c); addAndMakeVisible (b); };
setupBtn (bypassBtn, juce::Colour (0xffff3b30)); setupBtn (autoGainBtn, juce::Colour (0xff00b4d8)); setupBtn (sidechainBtn, juce::Colour (0xff9b5de5)); setupBtn (aiListenBtn, juce::Colour (0xff00f5d4));
osBox.addItemList ({ "2x OS", "4x OS", "8x OS", "16x OS" }, 1); addAndMakeVisible (osBox);
styleBox.addItemList ({ "Pop Modern", "Trap / Urban", "R&B Warm", "Rock Grit" }, 1); styleBox.onChange = [this] { processorRef.applyStylePreset (styleBox.getSelectedId() - 1); }; addAndMakeVisible (styleBox);
keyBox.addItemList ({ "C","C#","D","D#","E","F","F#","G","G#","A","A#","B" }, 1); addAndMakeVisible (keyBox); addAndMakeVisible (minorBtn);
juce::Colour cCyan (0xff00e5ff), cAmber (0xffffb703), cMint (0xff00f5d4), cViolet (0xffb565ff);
setupKnob (tuneKnob, tuneLbl, "TUNE SPEED", cCyan); setupKnob (formantKnob, formantLbl, "FORMANT", cCyan);
setupKnob (driveKnob, driveLbl, "PRE DRIVE", cAmber); setupKnob (hpfKnob, hpfLbl, "HPF", cAmber); setupKnob (lowKnob, lowLbl, "WARMTH", cAmber); setupKnob (airKnob, airLbl, "AIR 12K", cAmber); setupKnob (deEssKnob, deEssLbl, "DE-ESSER", cAmber);
setupKnob (compPeakKnob, compPeakLbl, "PEAK RED", cMint); setupKnob (compGainKnob, compGainLbl, "MAKEUP", cMint);
setupKnob (chorusKnob, chorusLbl, "DOUBLER", cViolet);
setupKnob (delayTimeKnob, delayTimeLbl, "DLY TIME", cViolet); setupKnob (delayFbKnob, delayFbLbl, "FEEDBACK", cViolet); setupKnob (delayToneKnob, delayToneLbl, "DLY TONE", cViolet); setupKnob (delayMixKnob, delayMixLbl, "DLY MIX", cViolet);
setupKnob (revSizeKnob, revSizeLbl, "REV SIZE", cViolet); setupKnob (revDampKnob, revDampLbl, "DAMPING", cViolet); setupKnob (revMixKnob, revMixLbl, "REV MIX", cViolet);
setupKnob (mixKnob, mixLbl, "WET / DRY", cCyan); setupKnob (trimKnob, trimLbl, "OUTPUT", cCyan);
bypassAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "bypass", bypassBtn); autoGainAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "autoGain", autoGainBtn);
    sidechainAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "scEnable", sidechainBtn); aiListenAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "aiListen", aiListenBtn); minorAtt = std::make_unique<ButtonAtt> (processorRef.apvts, "scaleMinor", minorBtn);
    osAtt = std::make_unique<ComboAtt> (processorRef.apvts, "osMode", osBox); styleAtt = std::make_unique<ComboAtt> (processorRef.apvts, "aiStyle", styleBox); keyAtt = std::make_unique<ComboAtt> (processorRef.apvts, "scaleRoot", keyBox);
    tuneAtt = std::make_unique<SliderAtt> (processorRef.apvts, "tuneCenter", tuneKnob); formantAtt = std::make_unique<SliderAtt> (processorRef.apvts, "formant", formantKnob);
    driveAtt = std::make_unique<SliderAtt> (processorRef.apvts, "preDrive", driveKnob); hpfAtt = std::make_unique<SliderAtt> (processorRef.apvts, "hpfFreq", hpfKnob); lowAtt = std::make_unique<SliderAtt> (processorRef.apvts, "lowGain", lowKnob); airAtt = std::make_unique<SliderAtt> (processorRef.apvts, "airGain", airKnob); deEssAtt = std::make_unique<SliderAtt> (processorRef.apvts, "deEss", deEssKnob);
    compPeakAtt = std::make_unique<SliderAtt> (processorRef.apvts, "compPeak", compPeakKnob); compGainAtt = std::make_unique<SliderAtt> (processorRef.apvts, "compGain", compGainKnob);
    chorusAtt = std::make_unique<SliderAtt> (processorRef.apvts, "chorusMix", chorusKnob);
    delayTimeAtt = std::make_unique<SliderAtt> (processorRef.apvts, "delayTime", delayTimeKnob); delayFbAtt = std::make_unique<SliderAtt> (processorRef.apvts, "delayFb", delayFbKnob); delayToneAtt = std::make_unique<SliderAtt> (processorRef.apvts, "delayTone", delayToneKnob); delayMixAtt = std::make_unique<SliderAtt> (processorRef.apvts, "delayMix", delayMixKnob);
    revSizeAtt = std::make_unique<SliderAtt> (processorRef.apvts, "revSize", revSizeKnob); revDampAtt = std::make_unique<SliderAtt> (processorRef.apvts, "revDamp", revDampKnob); revMixAtt = std::make_unique<SliderAtt> (processorRef.apvts, "revMix", revMixKnob);
    mixAtt = std::make_unique<SliderAtt> (processorRef.apvts, "mix", mixKnob); trimAtt = std::make_unique<SliderAtt> (processorRef.apvts, "outTrim", trimKnob);
setSize (980, 560); startTimerHz (30);
}
VoxAIAudioProcessorEditor::~VoxAIAudioProcessorEditor() { setLookAndFeel (nullptr); }
void VoxAIAudioProcessorEditor::setupKnob (juce::Slider& s, juce::Label& l, const juce::String& text, juce::Colour accent)
{
s.setSliderStyle (juce::Slider::RotaryHorizontalVerticalDrag); s.setTextBoxStyle (juce::Slider::TextBoxBelow, false, 58, 16);
s.setColour (juce::Slider::textBoxOutlineColourId, juce::Colours::transparentBlack); s.setColour (juce::Slider::rotarySliderFillColourId, accent); addAndMakeVisible (s);
l.setText (text, juce::dontSendNotification); l.setJustificationType (juce::Justification::centred); l.setFont (juce::FontOptions (10.5f, juce::Font::bold)); l.setColour (juce::Label::textColourId, juce::Colour (0xffb0bdd0)); addAndMakeVisible (l);
}
void VoxAIAudioProcessorEditor::timerCallback() { animVuIn = 0.7f * animVuIn + 0.3f * processorRef.vuIn; animVuOut = 0.7f * animVuOut + 0.3f * processorRef.vuOut; animGr = 0.7f * animGr + 0.3f * processorRef.vuGr; repaint(); }
void VoxAIAudioProcessorEditor::paint (juce::Graphics& g)
{
g.setGradientFill (juce::ColourGradient (juce::Colour (0xff141820), 0, 0, juce::Colour (0xff0a0c10), 0, (float) getHeight(), false)); g.fillAll();
g.setColour (juce::Colour (0xff1b202a)); g.fillRect (0, 0, getWidth(), 54);
g.setColour (juce::Colour (0xff00e5ff)); g.setFont (juce::FontOptions (21.0f, juce::Font::bold)); g.drawText ("VOX-AI", 18, 8, 140, 24, juce::Justification::left);
g.setColour (juce::Colour (0xff8a99ad)); g.setFont (juce::FontOptions (11.0f)); g.drawText ("by Iver Chambi", 18, 32, 140, 16, juce::Justification::left);
auto panel = [&](int x, int y, int w, int h, const juce::String& t, juce::Colour col)
{
g.setColour (juce::Colour (0xff171b23)); g.fillRoundedRectangle ((float) x, (float) y, (float) w, (float) h, 8.0f);
g.setColour (col.withAlpha (0.35f)); g.drawRoundedRectangle ((float) x, (float) y, (float) w, (float) h, 8.0f, 1.0f);
g.setColour (col); g.setFont (juce::FontOptions (11.5f, juce::Font::bold)); g.drawText (t, x + 12, y + 6, w - 24, 18, juce::Justification::left);
};
panel (14,  66, 260, 185, "PITCH & SCALE ENGINE", juce::Colour (0xff00e5ff));
panel (284, 66, 420, 185, "ANALOG PREAMP & TONAL EQ", juce::Colour (0xffffb703));
panel (714, 66, 252, 185, "OPTO COMP & DOUBLER", juce::Colour (0xff00f5d4));
panel (14,  262, 260, 284, "AI ENGINE & LIVE PITCH MONITOR", juce::Colour (0xff00e5ff));
panel (284, 262, 420, 138, "STEREO DELAY (PING-PONG)", juce::Colour (0xffb565ff));
panel (284, 408, 420, 138, "VOCAL HALL / PLATE REVERB", juce::Colour (0xffb565ff));
panel (714, 262, 252, 284, "MASTER & METERS", juce::Colour (0xff00e5ff));
// Pantalla en vivo dentro del modulo AI & Pitch Monitor
g.setColour (juce::Colour (0xff0c0f14)); g.fillRoundedRectangle (26.0f, 292.0f, 236.0f, 240.0f, 6.0f);
g.setColour (juce::Colour (0xff232b38)); g.drawRoundedRectangle (26.0f, 292.0f, 236.0f, 240.0f, 6.0f, 1.0f);
if (processorRef.getListenState() == 1)
{
g.setColour (juce::Colour (0xff00f5d4).withAlpha (0.25f)); g.fillRoundedRectangle (36.0f, 305.0f, 216.0f, 20.0f, 4.0f);
g.setColour (juce::Colour (0xff00f5d4)); g.fillRoundedRectangle (36.0f, 305.0f, 216.0f * processorRef.getListenProgress(), 20.0f, 4.0f);
g.setColour (juce::Colours::black); g.drawText ("AI LISTENING VOCAL...", 36, 305, 216, 20, juce::Justification::centred);
}
else
{
static const char* noteNames[12] = { "C","C#","D","D#","E","F","F#","G","G#","A","A#","B" };
bool v = processorRef.pitch.isVoiced.load();
int m = juce::roundToInt (processorRef.pitch.currentTarget.load());
juce::String noteStr = v && m > 0 ? juce::String (noteNames[m % 12]) + juce::String ((m / 12) - 1) : "--";
g.setColour (v ? juce::Colour (0xff00f5d4) : juce::Colour (0xff5c6b80));
g.setFont (juce::FontOptions (36.0f, juce::Font::bold));
g.drawText (noteStr, 36, 305, 216, 44, juce::Justification::centred);
g.setFont (juce::FontOptions (10.5f));
g.drawText (v ? "TARGET PITCH LOCKED" : "READY - SING OR PLAY VOCAL", 36, 350, 216, 16, juce::Justification::centred);
}
// Forma de onda en vivo en la pantalla
juce::Path wave;
int sp = processorRef.scopePos.load();
for (int i = 0; i < 128; ++i)
{
float x = 36.0f + (float) i * (216.0f / 127.0f);
float sample = juce::jlimit (-1.0f, 1.0f, processorRef.scopeWave[(size_t) ((sp + i) & 127)]);
float y = 445.0f - sample * 62.0f;
if (i == 0) wave.startNewSubPath (x, y); else wave.lineTo (x, y);
}
g.setColour (juce::Colour (0xff00e5ff));
g.strokePath (wave, juce::PathStrokeType (1.8f));
auto meter = [&](int x, int y, int w, int h, float val, juce::Colour col, const juce::String& lbl)
{
g.setColour (juce::Colour (0xff0c0f14)); g.fillRoundedRectangle ((float) x, (float) y, (float) w, (float) h, 3.0f);
float fh = h * juce::jlimit (0.0f, 1.0f, val);
g.setColour (col); g.fillRoundedRectangle ((float) x, (float) (y + h - fh), (float) w, fh, 3.0f);
g.setColour (juce::Colours::lightgrey); g.setFont (juce::FontOptions (10.0f)); g.drawText (lbl, x - 4, y + h + 3, w + 8, 14, juce::Justification::centred);
};
meter (755, 300, 20, 110, animVuIn, juce::Colour (0xff00e5ff), "IN");
meter (815, 300, 20, 110, animGr, juce::Colour (0xffff9f1c), "GR");
meter (875, 300, 20, 110, animVuOut, juce::Colour (0xff00f5d4), "OUT");
}
void VoxAIAudioProcessorEditor::resized()
{
aiListenBtn.setBounds (175, 13, 100, 28); styleBox.setBounds (285, 13, 135, 28); osBox.setBounds (430, 13, 90, 28);
autoGainBtn.setBounds (530, 13, 95, 28); sidechainBtn.setBounds (635, 13, 100, 28); bypassBtn.setBounds (875, 13, 90, 28);
auto pk = [](juce::Slider& s, juce::Label& l, int x, int y, int w = 74) { l.setBounds (x, y, w, 15); s.setBounds (x, y + 15, w, 78); };
keyBox.setBounds (28, 94, 65, 24); minorBtn.setBounds (102, 94, 75, 24);
pk (tuneKnob, tuneLbl, 34, 132, 95); pk (formantKnob, formantLbl, 155, 132, 95);
pk (driveKnob, driveLbl, 294, 110, 76); pk (hpfKnob, hpfLbl, 376, 110, 76); pk (lowKnob, lowLbl, 458, 110, 76); pk (airKnob, airLbl, 540, 110, 76); pk (deEssKnob, deEssLbl, 622, 110, 76);
pk (compPeakKnob, compPeakLbl, 724, 110, 76); pk (compGainKnob, compGainLbl, 804, 110, 76); pk (chorusKnob, chorusLbl, 884, 110, 76);
pk (delayTimeKnob, delayTimeLbl, 305, 288, 86); pk (delayFbKnob, delayFbLbl, 405, 288, 86); pk (delayToneKnob, delayToneLbl, 505, 288, 86); pk (delayMixKnob, delayMixLbl, 605, 288, 86);
pk (revSizeKnob, revSizeLbl, 325, 434, 96); pk (revDampKnob, revDampLbl, 445, 434, 96); pk (revMixKnob, revMixLbl, 565, 434, 96);
pk (mixKnob, mixLbl, 742, 438, 90); pk (trimKnob, trimLbl, 850, 438, 90);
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
