#!/usr/bin/env python3
# VOX-AI (Iver Chambi) - generador, mitad 1
import os
import struct
import zlib

FILES = {}

FILES[".github/workflows/build.yml"] = r'''name: Build VOX-AI (Windows VST3)

on:
  push:
  pull_request:
  workflow_dispatch:

jobs:
  windows:
    runs-on: windows-2022
    steps:
      - uses: actions/checkout@v4

      - name: Generate sources if missing
        if: hashFiles('Source/PluginProcessor.cpp') == ''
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
project(VOXAI VERSION 1.0.0 LANGUAGES C CXX)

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

juce_add_binary_data(VOXAIData SOURCES
    Resources/background.png
    Resources/knob.png)

file(GLOB VOXAI_SOURCES CONFIGURE_DEPENDS Source/*.cpp)
target_sources(VOXAI PRIVATE ${VOXAI_SOURCES})

target_compile_definitions(VOXAI PUBLIC
    JUCE_WEB_BROWSER=0
    JUCE_USE_CURL=0
    JUCE_VST3_CAN_REPLACE_VST2=0
    JUCE_DISPLAY_SPLASH_SCREEN=0)

target_link_libraries(VOXAI
    PRIVATE
        VOXAIData
        juce::juce_audio_utils
        juce::juce_dsp
    PUBLIC
        juce::juce_recommended_config_flags
        juce::juce_recommended_lto_flags
        juce::juce_recommended_warning_flags)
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
inline float gainToDb (float g)  { return 20.0f * std::log10 (std::max (g, 1.0e-6f)); }
inline float timeCoef (float seconds, double sr) { return std::exp (-1.0f / (float) (std::max (1.0e-5f, seconds) * sr)); }

struct Biquad
{
    float b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0;
    float z1[2] {}, z2[2] {};
    void set (const juce::IIRCoefficients& c)
    {
        b0 = c.coefficients[0]; b1 = c.coefficients[1]; b2 = c.coefficients[2];
        a1 = c.coefficients[3]; a2 = c.coefficients[4];
    }
    float process (int ch, float x)
    {
        const float y = b0 * x + z1[ch];
        z1[ch] = b1 * x - a1 * y + z2[ch];
        z2[ch] = b2 * x - a2 * y;
        return y;
    }
    void reset() { z1[0] = z1[1] = z2[0] = z2[1] = 0; }
};

// TPT SVF band-pass with unity gain at centre frequency
struct BandPass
{
    float a1 = 0, a2 = 0, a3 = 0, k = 1;
    float s1[3] {}, s2[3] {};
    void set (float freq, float q, double sr)
    {
        const float g = std::tan (juce::MathConstants<float>::pi * juce::jmin (freq, (float) sr * 0.45f) / (float) sr);
        k = 1.0f / q;
        a1 = 1.0f / (1.0f + g * (g + k)); a2 = g * a1; a3 = g * a2;
    }
    float process (int ch, float x)
    {
        const float v3 = x - s2[ch];
        const float v1 = a1 * s1[ch] + a2 * v3;
        const float v2 = s2[ch] + a2 * s1[ch] + a3 * v3;
        s1[ch] = 2.0f * v1 - s1[ch];
        s2[ch] = 2.0f * v2 - s2[ch];
        return k * v1;
    }
    void reset() { for (int i = 0; i < 3; ++i) s1[i] = s2[i] = 0; }
};

struct OverSampler
{
    std::unique_ptr<juce::dsp::Oversampling<float>> os[2];
    void prepare (int maxBlock)
    {
        for (int i = 0; i < 2; ++i)
        {
            os[i] = std::make_unique<juce::dsp::Oversampling<float>> (
                (size_t) 2, (size_t) (i + 1),
                juce::dsp::Oversampling<float>::filterHalfBandPolyphaseIIR, true, true);
            os[i]->initProcessing ((size_t) maxBlock);
        }
    }
    void reset() { for (auto& o : os) if (o) o->reset(); }
    int latency (int i) const { return juce::roundToInt (os[i]->getLatencyInSamples()); }
};

// Loudness-matched gain compensation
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
        const float a = timeCoef (0.3f, sr / (double) juce::jmax ((size_t) 1, out.getNumSamples()));
        const float o = power (out);
        if (in > 1.0e-6f)
        {
            inPow = a * inPow + (1.0f - a) * in;
            outPow = a * outPow + (1.0f - a) * o;
        }
        float target = 1.0f;
        if (enabled && outPow > 1.0e-9f)
            target = juce::jlimit (0.25f, 4.0f, std::sqrt (inPow / outPow));
        const float start = gain;
        gain += (target - gain) * (1.0f - a);
        const float step = (gain - start) / (float) juce::jmax ((size_t) 1, out.getNumSamples());
        for (size_t c = 0; c < out.getNumChannels(); ++c)
            for (size_t i = 0; i < out.getNumSamples(); ++i)
                out.getChannelPointer (c)[i] *= start + step * (float) i;
    }
    void reset() { inPow = outPow = 0; gain = 1; }
};

struct MidSide
{
    Biquad hp, shelf;
    void prepare (double sr)
    {
        hp.set (juce::IIRCoefficients::makeHighPass (sr, 150.0));
        shelf.set (juce::IIRCoefficients::makeHighShelf (sr, 3000.0, 0.707, dbToGain (2.5f)));
        hp.reset(); shelf.reset();
    }
    void process (float& l, float& r)
    {
        const float m = 0.5f * (l + r);
        const float s = shelf.process (0, hp.process (0, 0.5f * (l - r)));
        l = m + s; r = m - s;
    }
};

struct Blob
{
    double start = 0, end = 0;   // ppq
    float detected = 0;          // mean MIDI note
    float target = 0;            // edited MIDI note
    bool edited = false;
};

// Pitch detection (YIN), phrase capture and formant-preserving TD-PSOLA correction
class PitchBlobEngine
{
public:
    struct Settings
    {
        float center = 1.0f, drift = 0.5f, formant = 0.0f;
        bool autoSnap = true;
        int root = 0;
        bool minor = true;
    };

    void prepare (double sampleRate);
    void process (juce::AudioBuffer<float>& buffer, const Settings& s, double ppq, double ppqPerSample, bool playing);
    int getLatency() const { return latency; }

    std::vector<Blob> getBlobs() const;
    void setManualNote (int index, float midi);
    void clearEdit (int index);
    void clearBlobs();
    juce::ValueTree toValueTree() const;
    void fromValueTree (const juce::ValueTree& v);

    std::atomic<float> currentMidi { 0.0f }, currentTarget { 0.0f };

private:
    void detect();
    void updateTarget (const Settings& s, double ppq, bool playing);
    void renderGrain (float formantRatio);
    float nearestScaleNote (float midi, int root, bool minor) const;
    void closeBlob();

    static constexpr int ringSize = 1 << 16, ringMask = ringSize - 1;
    static constexpr int yinWindow = 512, yinMaxLag = 200;
    static constexpr size_t maxBlobs = 512;

    double sr = 44100.0;
    int latency = 2048, maxPeriod = 630, decim = 4, decimCount = 0, hopCount = 0, dsWrite = 0;
    float decimSum = 0;
    juce::int64 writePos = 0;
    double nextSynth = 0, analysisMark = 0;
    std::array<std::vector<float>, 2> in, out;
    std::vector<float> norm;
    std::array<float, 2048> ds {};
    std::array<float, yinWindow + yinMaxLag> frame {};
    std::array<float, yinMaxLag + 1> diff {};

    float period = 220.0f, detectedMidi = 0, smoothedCentre = 0, ratio = 1.0f;
    bool voiced = false;

    mutable juce::SpinLock lock;
    std::vector<Blob> blobs;
    Blob current;
    bool recording = false;
    int currentCount = 0;
};
} // namespace vox

class VoxAIAudioProcessor : public juce::AudioProcessor,
                            private juce::Thread,
                            private juce::AsyncUpdater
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
    double getTailLengthSeconds() const override { return 6.0; }
    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return "Default"; }
    void changeProgramName (int, const juce::String&) override {}
    void getStateInformation (juce::MemoryBlock&) override;
    void setStateInformation (const void*, int) override;
    juce::AudioProcessorParameter* getBypassParameter() const override;

    void startListening();
    int getListenState() const { return listenState.load(); }
    float getListenProgress() const { return listenProgress.load(); }

    juce::AudioProcessorValueTreeState apvts;
    vox::PitchBlobEngine pitch;

    std::atomic<float> inputLevel { 0 }, outputLevel { 0 }, gateGR { 0 }, fetGR { 0 }, optoGR { 0 }, deessGR { 0 };

private:
    static juce::AudioProcessorValueTreeState::ParameterLayout createLayout();
    float get (const char* id) const;
    void processChunk (juce::AudioBuffer<float>& main, const juce::AudioBuffer<float>* side, double ppq, double ppqPerSample, bool playing, double bpm);
    void processGate (juce::AudioBuffer<float>&);
    void processPreamp (juce::AudioBuffer<float>&, int osIndex);
    void processEQ (juce::AudioBuffer<float>&);
    void processReso (juce::AudioBuffer<float>&);
    void processComps (juce::AudioBuffer<float>&, int osIndex);
    void processDeEsserAir (juce::AudioBuffer<float>&);
    void processParallel (const juce::AudioBuffer<float>&, int osIndex);
    void processChorus (const juce::AudioBuffer<float>&);
    void processDelay (const juce::AudioBuffer<float>&, int osIndex, double bpm);
    void processReverb (const juce::AudioBuffer<float>&);
    void processClipper (juce::AudioBuffer<float>&, int osIndex);
    int totalLatency (int osIndex) const;

    void run() override;
    void handleAsyncUpdate() override;
    void analyse();
    void setParam (const juce::String& id, float value);

    double sr = 44100.0;
    int blockSize = 512;
    std::atomic<int> latencyToReport { 0 };

    vox::OverSampler osPre, osComp, osPar, osDelay, osClip;
    vox::AutoGain agPre, agEq, agFet, agOpto;

    float gateEnv = 0, gateGain = 1, noiseFloor = 0.001f;
    vox::Biquad preHpf, preShelf, preRoll, dcBlock;
    std::array<vox::Biquad, 4> eq;

    static constexpr int numReso = 16;
    std::array<vox::BandPass, numReso> resoBP, resoDet;
    std::array<float, numReso> resoEnv {}, resoRed {};

    float fetEnv = 0, optoFast = 0, optoSlow = 0, optoRms = 0;
    vox::Biquad deessHP, airShelf;
    float deessEnv = 0;

    float pcEnv = 0;
    vox::Biquad pcTone;
    std::array<std::vector<float>, 2> chorusBuf;
    int chorusPos = 0;
    float chorusPhase = 0;
    std::array<std::vector<float>, 2> delayBuf;
    int delayPos = 0;
    float delayTimeSmooth = 0;
    float dlLp[2] {}, dlHp[2] {};
    juce::Reverb reverb;
    juce::dsp::DelayLine<float, juce::dsp::DelayLineInterpolationTypes::None> preDelay, dryDelay, parAlign;
    vox::MidSide msChorus, msDelay, msReverb;

    float duckEnv = 0;
    std::vector<float> duckCurve;
    juce::AudioBuffer<float> dry, fxSum, parBus, chorusBus, delayBus, reverbBus;
    float lastTrim = 1.0f;

    std::atomic<int> listenState { 0 };   // 0 idle, 1 capturing, 2 analysing, 3 applying
    std::atomic<float> listenProgress { 0 };
    std::vector<float> capVoice, capBeat;
    int capPos = 0;
    bool capHasBeat = false, lastListenParam = false;
    std::vector<std::pair<juce::String, float>> analysisResult;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessor)
};
'''

FILES["Source/PluginProcessor.cpp"] = r'''#include "PluginProcessor.h"

#if __has_include("PluginEditor.h")
 #include "PluginEditor.h"
 #define VOXAI_HAS_EDITOR 1
#endif

using namespace vox;
using APVTS = juce::AudioProcessorValueTreeState;

//============================================================================== PitchBlobEngine
void PitchBlobEngine::prepare (double sampleRate)
{
    sr = sampleRate;
    maxPeriod = (int) (sr / 70.0);
    latency = maxPeriod * 4;
    decim = juce::jmax (1, (int) std::round (sr / 12000.0));
    for (int c = 0; c < 2; ++c)
    {
        in[(size_t) c].assign (ringSize, 0.0f);
        out[(size_t) c].assign (ringSize, 0.0f);
    }
    norm.assign (ringSize, 0.0f);
    ds.fill (0.0f);
    writePos = 0; nextSynth = 0; analysisMark = 0;
    decimCount = hopCount = dsWrite = 0; decimSum = 0;
    period = (float) (sr / 200.0); ratio = 1.0f; voiced = false; smoothedCentre = 0;
    const juce::SpinLock::ScopedLockType sl (lock);
    blobs.reserve (maxBlobs);
    recording = false;
}

void PitchBlobEngine::detect()
{
    constexpr int len = yinWindow + yinMaxLag;
    double energy = 0;
    for (int i = 0; i < len; ++i)
    {
        frame[(size_t) i] = ds[(size_t) ((dsWrite - len + i + 2048) & 2047)];
        energy += (double) frame[(size_t) i] * frame[(size_t) i];
    }
    voiced = false;
    if (energy / len < 1.0e-5) return;

    const double dsr = sr / decim;
    const int minLag = juce::jmax (2, (int) (dsr / 1000.0));
    const int maxLag = juce::jmin ((int) yinMaxLag, (int) (dsr / 70.0));
    double running = 0;
    diff[0] = 1.0f;
    for (int tau = 1; tau <= maxLag; ++tau)
    {
        float d = 0;
        for (int i = 0; i < yinWindow; ++i)
        {
            const float x = frame[(size_t) i] - frame[(size_t) (i + tau)];
            d += x * x;
        }
        running += d;
        diff[(size_t) tau] = running > 0 ? (float) (d * tau / running) : 1.0f;
    }
    int best = -1;
    for (int tau = minLag; tau < maxLag; ++tau)
        if (diff[(size_t) tau] < 0.15f)
        {
            while (tau + 1 < maxLag && diff[(size_t) (tau + 1)] < diff[(size_t) tau]) ++tau;
            best = tau;
            break;
        }
    if (best < 1) return;

    const float a = diff[(size_t) (best - 1)], b = diff[(size_t) best], c = diff[(size_t) (best + 1)];
    const float den = a - 2.0f * b + c;
    const float shift = std::abs (den) > 1.0e-9f ? 0.5f * (a - c) / den : 0.0f;
    const float f0 = (float) (dsr / (best + juce::jlimit (-1.0f, 1.0f, shift)));
    period = juce::jlimit (32.0f, (float) maxPeriod, (float) sr / f0);
    detectedMidi = 69.0f + 12.0f * std::log2 (f0 / 440.0f);
    voiced = true;
}

float PitchBlobEngine::nearestScaleNote (float midi, int root, bool minor) const
{
    static const int maj[7] = { 0, 2, 4, 5, 7, 9, 11 };
    static const int mnr[7] = { 0, 2, 3, 5, 7, 8, 10 };
    const int* scale = minor ? mnr : maj;
    float best = std::round (midi), bestDist = 100.0f;
    for (int n = (int) midi - 3; n <= (int) midi + 3; ++n)
    {
        const int pc = ((n - root) % 12 + 12) % 12;
        for (int i = 0; i < 7; ++i)
            if (scale[i] == pc && std::abs ((float) n - midi) < bestDist)
            {
                best = (float) n;
                bestDist = std::abs ((float) n - midi);
            }
    }
    return best;
}

void PitchBlobEngine::closeBlob()
{
    if (! recording) return;
    recording = false;
    if (currentCount < 8 || current.end <= current.start) return;
    for (auto it = blobs.begin(); it != blobs.end();)
    {
        const bool overlap = it->start < current.end && it->end > current.start;
        if (overlap && it->edited) return;
        if (overlap) it = blobs.erase (it);
        else ++it;
    }
    if (blobs.size() < maxBlobs)
    {
        auto pos = std::lower_bound (blobs.begin(), blobs.end(), current.start,
                                     [] (const Blob& b, double v) { return b.start < v; });
        blobs.insert (pos, current);
    }
}

void PitchBlobEngine::updateTarget (const Settings& s, double ppq, bool playing)
{
    const juce::SpinLock::ScopedTryLockType sl (lock);
    const Blob* edit = nullptr;
    if (sl.isLocked())
    {
        if (playing)
            for (const auto& b : blobs)
                if (b.edited && ppq >= b.start && ppq <= b.end) { edit = &b; break; }

        if (recording && (! voiced || ! playing || std::abs (detectedMidi - current.detected) > 1.2f || ppq < current.end))
            closeBlob();

        if (voiced && playing)
        {
            if (! recording)
            {
                recording = true;
                current = { ppq, ppq, detectedMidi, detectedMidi, false };
                currentCount = 1;
            }
            else
            {
                ++currentCount;
                current.detected += (detectedMidi - current.detected) / (float) currentCount;
                current.target = current.detected;
                current.end = ppq;
            }
        }
    }

    float semis = 0;
    if (voiced)
    {
        if (smoothedCentre <= 0 || std::abs (detectedMidi - smoothedCentre) > 1.5f) smoothedCentre = detectedMidi;
        smoothedCentre += 0.08f * (detectedMidi - smoothedCentre);
        if (edit != nullptr)
        {
            semis = (edit->target - smoothedCentre) + (smoothedCentre - detectedMidi) * s.drift;
            currentTarget = edit->target;
        }
        else if (s.autoSnap)
        {
            const float t = nearestScaleNote (smoothedCentre, s.root, s.minor);
            semis = (t - smoothedCentre) * s.center + (smoothedCentre - detectedMidi) * s.drift;
            currentTarget = t;
        }
        currentMidi = detectedMidi;
    }
    else
    {
        smoothedCentre = 0;
        currentMidi = 0.0f;
    }
    const float wanted = std::pow (2.0f, juce::jlimit (-12.0f, 12.0f, semis) / 12.0f);
    ratio += 0.6f * (wanted - ratio);
}

void PitchBlobEngine::renderGrain (float formantRatio)
{
    const double p = voiced ? (double) period : sr / 200.0;
    while (analysisMark + p * 0.5 < nextSynth) analysisMark += p;
    if (std::abs (analysisMark - nextSynth) > p) analysisMark = nextSynth;

    const int half = (int) p;
    const juce::int64 centre = (juce::int64) std::llround (nextSynth);
    const double source = std::floor (analysisMark + 0.5);
    for (int k = -half; k <= half; ++k)
    {
        const float win = 0.5f + 0.5f * std::cos (juce::MathConstants<float>::pi * (float) k / (float) half);
        const double pos = source + k * (double) formantRatio;
        const juce::int64 i0 = (juce::int64) std::floor (pos);
        const float frac = (float) (pos - (double) i0);
        const int dst = (int) ((centre + k) & ringMask);
        for (size_t c = 0; c < 2; ++c)
        {
            const float a = in[c][(size_t) (i0 & ringMask)];
            const float b = in[c][(size_t) ((i0 + 1) & ringMask)];
            out[c][(size_t) dst] += (a + frac * (b - a)) * win;
        }
        norm[(size_t) dst] += win;
    }
    nextSynth += p / (voiced ? (double) ratio : 1.0);
}

void PitchBlobEngine::process (juce::AudioBuffer<float>& buffer, const Settings& s, double ppq, double ppqPerSample, bool playing)
{
    const int n = buffer.getNumSamples();
    auto* l = buffer.getWritePointer (0);
    auto* r = buffer.getWritePointer (1);
    const float formantRatio = std::pow (2.0f, s.formant / 12.0f);

    for (int i = 0; i < n; ++i)
    {
        in[0][(size_t) (writePos & ringMask)] = l[i];
        in[1][(size_t) (writePos & ringMask)] = r[i];

        decimSum += 0.5f * (l[i] + r[i]);
        if (++decimCount >= decim)
        {
            ds[(size_t) dsWrite] = decimSum / (float) decim;
            dsWrite = (dsWrite + 1) & 2047;
            decimSum = 0; decimCount = 0;
        }
        if (++hopCount >= 256)
        {
            hopCount = 0;
            detect();
            updateTarget (s, ppq + i * ppqPerSample, playing);
        }

        while (nextSynth + 2.5 * maxPeriod <= (double) writePos)
            renderGrain (formantRatio);

        const juce::int64 rd = writePos - latency;
        float yl = 0, yr = 0;
        if (rd >= 0)
        {
            const size_t k = (size_t) (rd & ringMask);
            const float nm = norm[k] > 0.1f ? norm[k] : 1.0f;
            yl = out[0][k] / nm;
            yr = out[1][k] / nm;
            out[0][k] = out[1][k] = 0.0f;
            norm[k] = 0.0f;
        }
        l[i] = yl; r[i] = yr;
        ++writePos;
    }
}

std::vector<Blob> PitchBlobEngine::getBlobs() const
{
    const juce::SpinLock::ScopedLockType sl (lock);
    return blobs;
}

void PitchBlobEngine::setManualNote (int index, float midi)
{
    const juce::SpinLock::ScopedLockType sl (lock);
    if (juce::isPositiveAndBelow (index, (int) blobs.size()))
    {
        blobs[(size_t) index].target = midi;
        blobs[(size_t) index].edited = true;
    }
}

void PitchBlobEngine::clearEdit (int index)
{
    const juce::SpinLock::ScopedLockType sl (lock);
    if (juce::isPositiveAndBelow (index, (int) blobs.size()))
    {
        blobs[(size_t) index].target = blobs[(size_t) index].detected;
        blobs[(size_t) index].edited = false;
    }
}

void PitchBlobEngine::clearBlobs()
{
    const juce::SpinLock::ScopedLockType sl (lock);
    blobs.clear();
    recording = false;
}

juce::ValueTree PitchBlobEngine::toValueTree() const
{
    juce::ValueTree v ("BLOBS");
    for (const auto& b : getBlobs())
    {
        juce::ValueTree c ("B");
        c.setProperty ("s", b.start, nullptr);
        c.setProperty ("e", b.end, nullptr);
        c.setProperty ("d", b.detected, nullptr);
        c.setProperty ("t", b.target, nullptr);
        c.setProperty ("m", b.edited, nullptr);
        v.appendChild (c, nullptr);
    }
    return v;
}

void PitchBlobEngine::fromValueTree (const juce::ValueTree& v)
{
    const juce::SpinLock::ScopedLockType sl (lock);
    blobs.clear();
    recording = false;
    for (const auto& c : v)
        if (blobs.size() < maxBlobs)
            blobs.push_back ({ (double) c["s"], (double) c["e"], (float) c["d"], (float) c["t"], (bool) c["m"] });
}

//============================================================================== Parameters
APVTS::ParameterLayout VoxAIAudioProcessor::createLayout()
{
    APVTS::ParameterLayout layout;
    auto f = [&layout] (const char* id, const char* name, float lo, float hi, float def, float skewCentre = 0.0f)
    {
        juce::NormalisableRange<float> range (lo, hi);
        if (skewCentre > 0) range.setSkewForCentre (skewCentre);
        layout.add (std::make_unique<juce::AudioParameterFloat> (juce::ParameterID { id, 1 }, name, range, def));
    };
    auto b = [&layout] (const char* id, const char* name, bool def)
    {
        layout.add (std::make_unique<juce::AudioParameterBool> (juce::ParameterID { id, 1 }, name, def));
    };
    auto c = [&layout] (const char* id, const char* name, juce::StringArray items, int def)
    {
        layout.add (std::make_unique<juce::AudioParameterChoice> (juce::ParameterID { id, 1 }, name, items, def));
    };

    b ("ai_listen", "AI Listen", false);
    f ("ai_intensity", "AI Intensity", 0, 100, 60);
    c ("style", "Style / Vibe", { "Pop / Modern", "Urban / Trap", "Podcast / Voice" }, 0);
    f ("output_trim", "Output Trim", -18, 18, 0);
    b ("auto_gain", "Auto Gain", true);
    b ("bypass", "Bypass", false);
    f ("mix", "Wet/Dry Mix", 0, 100, 100);
    b ("sidechain_on", "Sidechain", true);
    c ("oversampling", "Oversampling", { "2x", "4x" }, 0);

    f ("pitch_center", "Pitch Center", 0, 100, 80);
    f ("pitch_drift", "Pitch Drift", 0, 100, 30);
    f ("formant", "Formant", -12, 12, 0);
    b ("auto_snap", "Auto-Snap To Beat", true);
    c ("key_root", "Key", { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" }, 0);
    c ("key_scale", "Scale", { "Minor", "Major" }, 0);
    b ("key_lock", "AI Key Follow", true);

    f ("gate_thresh", "Gate Threshold", -80, -20, -55);
    f ("gate_reduction", "Gate Reduction", 0, 40, 12);
    b ("gate_auto", "Gate AI Auto", true);

    f ("pre_gain", "Preamp Input Gain", -12, 24, 0);
    f ("pre_hpf", "Preamp High-Pass", 20, 300, 80, 90);
    c ("pre_type", "Saturation Type", { "Tube", "Solid State" }, 0);
    f ("pre_drive", "Drive", 0, 100, 20);

    f ("eq1_freq", "EQ1 Freq", 40, 400, 150, 130);
    f ("eq1_gain", "EQ1 Gain", -18, 18, 0);
    f ("eq1_q", "EQ1 Q", 0.3f, 10, 0.9f, 1.5f);
    f ("eq2_freq", "EQ2 Freq", 150, 1500, 400, 450);
    f ("eq2_gain", "EQ2 Gain", -18, 18, 0);
    f ("eq2_q", "EQ2 Q", 0.3f, 10, 1.4f, 1.5f);
    f ("eq3_freq", "EQ3 Freq", 800, 6000, 2500, 2200);
    f ("eq3_gain", "EQ3 Gain", -18, 18, 0);
    f ("eq3_q", "EQ3 Q", 0.3f, 10, 1.2f, 1.5f);
    f ("eq4_freq", "EQ4 Freq", 3000, 16000, 7000, 7000);
    f ("eq4_gain", "EQ4 Gain", -18, 18, 0);
    f ("eq4_q", "EQ4 Q", 0.3f, 10, 0.8f, 1.5f);

    b ("reso_active", "Reso AI Active", true);
    f ("reso_depth", "Reso Depth", 0, 100, 35);
    f ("reso_sharp", "Reso Sharpness", 0, 100, 50);
    f ("reso_select", "Reso Selectivity", 0, 100, 50);
    f ("reso_speed", "Reso Speed", 0, 100, 50);
    f ("reso_hpf", "Reso HPF", 100, 4000, 300, 700);

    f ("fet_input", "FET Input", 0, 36, 8);
    f ("fet_attack", "FET Attack ms", 0.02f, 0.8f, 0.15f);
    f ("fet_release", "FET Release ms", 50, 1100, 180, 300);
    c ("fet_ratio", "FET Ratio", { "4", "8", "12", "20", "All" }, 0);

    f ("opto_peak", "Opto Peak Reduction", 0, 100, 35);
    f ("opto_gain", "Opto Gain", -6, 12, 0);
    c ("opto_mode", "Opto Mode", { "Compress", "Limit" }, 0);

    f ("de_thresh", "De-Ess Threshold", -60, 0, -28);
    f ("de_freq", "De-Ess Frequency", 3000, 12000, 6500, 6500);
    f ("air_gain", "Air Gain", 0, 12, 3);
    c ("air_band", "Air Band", { "10 kHz", "16 kHz", "40 kHz" }, 1);
    b ("air_on", "Air & Shine", true);

    b ("pc_on", "Parallel Comp Routing", true);
    f ("pc_crush", "Crush", 0, 100, 60);
    f ("pc_tone", "Tone", -100, 100, 15);
    c ("pc_attack", "Parallel Attack", { "Fast", "Slow" }, 0);
    f ("pc_send", "Parallel Send", 0, 100, 20);

    b ("ch_on", "Chorus Routing", true);
    f ("ch_rate", "Chorus Rate", 0.05f, 5, 0.6f, 1);
    f ("ch_depth", "Chorus Depth", 0, 100, 35);
    f ("ch_width", "Chorus Width", 0, 100, 80);
    c ("ch_voices", "Chorus Voices", { "2", "4" }, 0);
    f ("ch_send", "Chorus Send", 0, 100, 10);

    b ("dl_on", "Delay Routing", true);
    c ("dl_time", "Delay Time", { "1/4", "1/8D", "1/8" }, 0);
    b ("dl_pingpong", "Ping-Pong", true);
    f ("dl_feedback", "Delay Feedback", 0, 90, 30);
    f ("dl_tape", "Tape Saturation", 0, 100, 35);
    f ("dl_filter", "Delay Filter", 800, 12000, 4500, 4000);
    f ("dl_duck", "Delay Ducking", 0, 100, 60);
    f ("dl_send", "Delay Send", 0, 100, 15);

    b ("rv_on", "Reverb Routing", true);
    c ("rv_preset", "Reverb Preset", { "ROA Ambient", "Dark Hall", "Plate" }, 0);
    f ("rv_decay", "Reverb Decay", 0, 100, 45);
    f ("rv_damp", "Reverb Damping", 0, 100, 50);
    f ("rv_predelay", "Reverb Pre-Delay ms", 0, 200, 30);
    f ("rv_duck", "Reverb Ducking", 0, 100, 50);
    f ("rv_send", "Reverb Send", 0, 100, 18);
    return layout;
}

//============================================================================== Processor
VoxAIAudioProcessor::VoxAIAudioProcessor()
    : AudioProcessor (BusesProperties()
          .withInput ("Input", juce::AudioChannelSet::stereo(), true)
          .withOutput ("Output", juce::AudioChannelSet::stereo(), true)
          .withInput ("Sidechain", juce::AudioChannelSet::stereo(), false)),
      juce::Thread ("VOXAI Analysis"),
      apvts (*this, nullptr, "VOXAI", createLayout())
{
    startThread();
}

VoxAIAudioProcessor::~VoxAIAudioProcessor()
{
    stopThread (4000);
    cancelPendingUpdate();
}

bool VoxAIAudioProcessor::isBusesLayoutSupported (const BusesLayout& l) const
{
    if (l.getMainInputChannelSet() != juce::AudioChannelSet::stereo()
        || l.getMainOutputChannelSet() != juce::AudioChannelSet::stereo())
        return false;
    const auto sc = l.getChannelSet (true, 1);
    return sc.isDisabled() || sc == juce::AudioChannelSet::mono() || sc == juce::AudioChannelSet::stereo();
}

float VoxAIAudioProcessor::get (const char* id) const { return apvts.getRawParameterValue (id)->load(); }

juce::AudioProcessorParameter* VoxAIAudioProcessor::getBypassParameter() const { return apvts.getParameter ("bypass"); }

int VoxAIAudioProcessor::totalLatency (int i) const
{
    return pitch.getLatency() + osPre.latency (i) + osComp.latency (i) + osPar.latency (i) + osClip.latency (i);
}

void VoxAIAudioProcessor::prepareToPlay (double sampleRate, int samplesPerBlock)
{
    stopThread (4000);
    cancelPendingUpdate();
    sr = sampleRate;
    blockSize = juce::jmax (32, samplesPerBlock);

    for (auto* o : { &osPre, &osComp, &osPar, &osDelay, &osClip }) o->prepare (blockSize);
    pitch.prepare (sr);

    for (auto* buf : { &dry, &fxSum, &parBus, &chorusBus, &delayBus, &reverbBus })
        buf->setSize (2, blockSize);
    duckCurve.assign ((size_t) blockSize, 0.0f);

    for (auto& v : chorusBuf) v.assign ((size_t) (sr * 0.1) + 4, 0.0f);
    for (auto& v : delayBuf)  v.assign ((size_t) (sr * 4.0 * 2.5) + 4, 0.0f);
    chorusPos = delayPos = 0; chorusPhase = 0; delayTimeSmooth = 0;
    dlLp[0] = dlLp[1] = dlHp[0] = dlHp[1] = 0;

    const juce::dsp::ProcessSpec spec { sr, (juce::uint32) blockSize, 2 };
    for (auto* d : { &preDelay, &dryDelay, &parAlign })
    {
        d->setMaximumDelayInSamples ((int) (sr * 0.5));
        d->prepare (spec);
        d->reset();
    }
    reverb.setSampleRate (sr);
    reverb.reset();
    msChorus.prepare (sr); msDelay.prepare (sr); msReverb.prepare (sr);

    for (auto* a : { &agPre, &agEq, &agFet, &agOpto }) a->reset();
    for (auto* q : { &preHpf, &preShelf, &preRoll, &dcBlock, &deessHP, &airShelf, &pcTone }) q->reset();
    for (auto& q : eq) q.reset();
    for (int i = 0; i < numReso; ++i) { resoBP[(size_t) i].reset(); resoDet[(size_t) i].reset(); }
    resoEnv.fill (0); resoRed.fill (0);
    gateEnv = 0; gateGain = 1; noiseFloor = 0.001f;
    fetEnv = optoFast = optoSlow = optoRms = deessEnv = pcEnv = duckEnv = 0;
    lastTrim = dbToGain (get ("output_trim"));

    capVoice.assign ((size_t) (sr * 4.0), 0.0f);
    capBeat.assign ((size_t) (sr * 4.0), 0.0f);
    capPos = 0; listenState = 0; listenProgress = 0;

    latencyToReport = totalLatency ((int) get ("oversampling"));
    setLatencySamples (latencyToReport);
    startThread();
}

void VoxAIAudioProcessor::startListening()
{
    int expected = 0;
    if (! capVoice.empty() && listenState.compare_exchange_strong (expected, 4))
    {
        capPos = 0; capHasBeat = false; listenProgress = 0;
        listenState = 1;
    }
}

void VoxAIAudioProcessor::processBlock (juce::AudioBuffer<float>& buffer, juce::MidiBuffer&)
{
    juce::ScopedNoDenormals noDenormals;
    auto mainBus = getBusBuffer (buffer, true, 0);
    if (mainBus.getNumChannels() < 2 || buffer.getNumSamples() == 0) return;

    juce::AudioBuffer<float> sideBus;
    if (getBusCount (true) > 1 && getBus (true, 1)->isEnabled() && get ("sidechain_on") > 0.5f)
        sideBus = getBusBuffer (buffer, true, 1);

    double bpm = 120.0, ppq = 0.0;
    bool playing = false;
    if (auto* ph = getPlayHead())
        if (auto pos = ph->getPosition())
        {
            if (auto v = pos->getBpm()) bpm = juce::jlimit (40.0, 300.0, *v);
            if (auto v = pos->getPpqPosition()) { ppq = *v; playing = pos->getIsPlaying(); }
        }
    const double ppqPerSample = bpm / 60.0 / sr;

    const bool listenParam = get ("ai_listen") > 0.5f;
    if (listenParam && ! lastListenParam) startListening();
    lastListenParam = listenParam;

    for (int start = 0; start < buffer.getNumSamples(); start += blockSize)
    {
        const int n = juce::jmin (blockSize, buffer.getNumSamples() - start);
        juce::AudioBuffer<float> main (mainBus.getArrayOfWritePointers(), 2, start, n);
        juce::AudioBuffer<float> side;
        if (sideBus.getNumChannels() > 0)
            side.setDataToReferTo (sideBus.getArrayOfWritePointers(), sideBus.getNumChannels(), start, n);
        processChunk (main, sideBus.getNumChannels() > 0 ? &side : nullptr,
                      ppq + start * ppqPerSample, ppqPerSample, playing, bpm);
    }
}

void VoxAIAudioProcessor::processChunk (juce::AudioBuffer<float>& main, const juce::AudioBuffer<float>* side,
                                        double ppq, double ppqPerSample, bool playing, double bpm)
{
    const int n = main.getNumSamples();
    const int osIndex = (int) get ("oversampling");
    inputLevel = main.getMagnitude (0, n);

    if (listenState.load() == 1)
    {
        const int count = juce::jmin (n, (int) capVoice.size() - capPos);
        for (int i = 0; i < count; ++i)
        {
            capVoice[(size_t) (capPos + i)] = 0.5f * (main.getSample (0, i) + main.getSample (1, i));
            float beat = 0;
            if (side != nullptr)
                for (int c = 0; c < side->getNumChannels(); ++c)
                    beat += side->getSample (c, i) / (float) side->getNumChannels();
            capBeat[(size_t) (capPos + i)] = beat;
            if (std::abs (beat) > 0.001f) capHasBeat = true;
        }
        capPos += count;
        listenProgress = (float) capPos / (float) capVoice.size();
        if (capPos >= (int) capVoice.size()) listenState = 2;
    }

    const int lat = totalLatency (osIndex);
    if (latencyToReport.exchange (lat) != lat) triggerAsyncUpdate();

    dryDelay.setDelay ((float) lat);
    for (int c = 0; c < 2; ++c)
        for (int i = 0; i < n; ++i)
        {
            dryDelay.pushSample (c, main.getSample (c, i));
            dry.setSample (c, i, dryDelay.popSample (c));
        }

    processGate (main);

    PitchBlobEngine::Settings ps;
    ps.center = get ("pitch_center") * 0.01f;
    ps.drift = get ("pitch_drift") * 0.01f;
    ps.formant = get ("formant");
    ps.autoSnap = get ("auto_snap") > 0.5f;
    ps.root = (int) get ("key_root");
    ps.minor = get ("key_scale") < 0.5f;
    pitch.process (main, ps, ppq - pitch.getLatency() * ppqPerSample * 0.5, ppqPerSample, playing);

    processPreamp (main, osIndex);
    processEQ (main);
    processReso (main);
    processComps (main, osIndex);
    processDeEsserAir (main);

    // internal sidechain for ducking
    const float atk = timeCoef (0.005f, sr), rel = timeCoef (0.3f, sr);
    for (int i = 0; i < n; ++i)
    {
        const float x = std::max (std::abs (main.getSample (0, i)), std::abs (main.getSample (1, i)));
        const float a = x > duckEnv ? atk : rel;
        duckEnv = a * duckEnv + (1.0f - a) * x;
        duckCurve[(size_t) i] = juce::jlimit (0.0f, 1.0f, (gainToDb (duckEnv) + 45.0f) / 25.0f);
    }

    fxSum.clear();
    processParallel (main, osIndex);
    processChorus (main);
    processDelay (main, osIndex, bpm);
    processReverb (main);

    parAlign.setDelay ((float) osPar.latency (osIndex));
    for (int c = 0; c < 2; ++c)
        for (int i = 0; i < n; ++i)
        {
            parAlign.pushSample (c, main.getSample (c, i));
            main.setSample (c, i, parAlign.popSample (c) + fxSum.getSample (c, i));
        }

    processClipper (main, osIndex);

    const float trim = dbToGain (get ("output_trim"));
    main.applyGainRamp (0, n, lastTrim, trim);
    lastTrim = trim;

    const float wet = get ("bypass") > 0.5f ? 0.0f : get ("mix") * 0.01f;
    for (int c = 0; c < 2; ++c)
        for (int i = 0; i < n; ++i)
            main.setSample (c, i, wet * main.getSample (c, i) + (1.0f - wet) * dry.getSample (c, i));
    outputLevel = main.getMagnitude (0, n);
}

//============================================================================== Serial chain
void VoxAIAudioProcessor::processGate (juce::AudioBuffer<float>& b)
{
    const bool autoMode = get ("gate_auto") > 0.5f;
    const float floorGain = dbToGain (-get ("gate_reduction"));
    const float thresh = autoMode ? juce::jlimit (-70.0f, -35.0f, gainToDb (noiseFloor) + 9.0f) : get ("gate_thresh");
    const float open = dbToGain (thresh), close = open * 0.7f;
    const float envRel = timeCoef (0.05f, sr), up = timeCoef (0.002f, sr), down = timeCoef (0.12f, sr);
    const float rise = 1.0f + (float) (0.3 / sr);

    for (int i = 0; i < b.getNumSamples(); ++i)
    {
        const float x = std::max (std::abs (b.getSample (0, i)), std::abs (b.getSample (1, i)));
        gateEnv = std::max (x, envRel * gateEnv);
        noiseFloor = gateEnv < noiseFloor ? std::max (gateEnv, 1.0e-5f) : std::min (noiseFloor * rise, 0.05f);
        float target = gateGain;
        if (gateEnv > open) target = 1.0f;
        else if (gateEnv < close) target = floorGain;
        const float a = target > gateGain ? up : down;
        gateGain = a * gateGain + (1.0f - a) * target;
        for (int c = 0; c < 2; ++c) b.setSample (c, i, b.getSample (c, i) * gateGain);
    }
    gateGR = -gainToDb (gateGain);
}

void VoxAIAudioProcessor::processPreamp (juce::AudioBuffer<float>& b, int osIndex)
{
    const bool tube = get ("pre_type") < 0.5f;
    const float drive = get ("pre_drive") * 0.01f;
    const float inGain = dbToGain (get ("pre_gain"));
    const float k = 0.3f + drive * 5.0f;

    preHpf.set (juce::IIRCoefficients::makeHighPass (sr, get ("pre_hpf")));
    for (int c = 0; c < 2; ++c)
        for (int i = 0; i < b.getNumSamples(); ++i)
            b.setSample (c, i, preHpf.process (c, b.getSample (c, i)));

    juce::dsp::AudioBlock<float> block (b);
    const float inPow = AutoGain::power (block);
    auto& os = *osPre.os[osIndex];
    auto up = os.processSamplesUp (block);
    const double osr = sr * (2 << osIndex);

    preShelf.set (juce::IIRCoefficients::makeLowShelf (osr, 110.0, 0.707, dbToGain (tube ? 1.0f + 2.0f * drive : 0.0f)));
    preRoll.set (juce::IIRCoefficients::makeLowPass (osr, 19500.0, 0.6));
    dcBlock.set (juce::IIRCoefficients::makeHighPass (osr, 12.0));

    const float bias = 0.35f;
    const float tb = std::tanh (bias);
    const float tubeNorm = 1.0f / (k * (1.0f - tb * tb));

    for (int c = 0; c < 2; ++c)
    {
        auto* d = up.getChannelPointer ((size_t) c);
        for (size_t i = 0; i < up.getNumSamples(); ++i)
        {
            float x = d[i] * inGain;
            if (tube)
            {
                x = preShelf.process (c, x);
                x = (std::tanh (k * x + bias) - tb) * tubeNorm;
                x = dcBlock.process (c, x);
            }
            else
            {
                x = preRoll.process (c, std::tanh (k * x) / k);
            }
            d[i] = x;
        }
    }
    os.processSamplesDown (block);
    agPre.apply (inPow, block, sr, get ("auto_gain") > 0.5f);
}

void VoxAIAudioProcessor::processEQ (juce::AudioBuffer<float>& b)
{
    static const char* fr[4] = { "eq1_freq", "eq2_freq", "eq3_freq", "eq4_freq" };
    static const char* gn[4] = { "eq1_gain", "eq2_gain", "eq3_gain", "eq4_gain" };
    static const char* qs[4] = { "eq1_q", "eq2_q", "eq3_q", "eq4_q" };
    for (int k = 0; k < 4; ++k)
        eq[(size_t) k].set (juce::IIRCoefficients::makePeakFilter (sr, juce::jmin ((double) get (fr[k]), sr * 0.45),
                                                                  get (qs[k]), dbToGain (get (gn[k]))));
    juce::dsp::AudioBlock<float> block (b);
    const float inPow = AutoGain::power (block);
    bool additive = false;
    for (int k = 0; k < 4; ++k) additive = additive || get (gn[k]) > 0.05f;
    for (int c = 0; c < 2; ++c)
    {
        auto* d = b.getWritePointer (c);
        for (int i = 0; i < b.getNumSamples(); ++i)
            for (auto& q : eq) d[i] = q.process (c, d[i]);
    }
    agEq.apply (inPow, block, sr, additive && get ("auto_gain") > 0.5f);
}

void VoxAIAudioProcessor::processReso (juce::AudioBuffer<float>& b)
{
    if (get ("reso_active") < 0.5f) return;
    const float depth = get ("reso_depth") * 0.01f;
    const float q = 3.0f + get ("reso_sharp") * 0.11f;
    const float margin = 1.2f + get ("reso_select") * 0.025f;
    const float speed = get ("reso_speed") * 0.01f;
    const float hpf = get ("reso_hpf");
    const float atk = timeCoef (0.03f - 0.027f * speed, sr), rel = timeCoef (0.25f - 0.2f * speed, sr);

    std::array<float, numReso> freq {};
    for (int k = 0; k < numReso; ++k)
    {
        freq[(size_t) k] = 200.0f * std::pow (60.0f, (float) k / (float) (numReso - 1));
        resoBP[(size_t) k].set (freq[(size_t) k], q, sr);
        resoDet[(size_t) k].set (freq[(size_t) k], q, sr);
    }

    for (int i = 0; i < b.getNumSamples(); ++i)
    {
        const float mono = 0.5f * (b.getSample (0, i) + b.getSample (1, i));
        for (size_t k = 0; k < (size_t) numReso; ++k)
        {
            const float x = std::abs (resoDet[k].process (0, mono));
            const float a = x > resoEnv[k] ? atk : rel;
            resoEnv[k] = a * resoEnv[k] + (1.0f - a) * x;
        }
        if ((i & 15) == 0)
            for (int k = 0; k < numReso; ++k)
            {
                float sum = 0; int count = 0;
                for (int j = juce::jmax (0, k - 3); j <= juce::jmin (numReso - 1, k + 3); ++j)
                    if (j != k) { sum += resoEnv[(size_t) j]; ++count; }
                const float ref = sum / (float) count * margin + 1.0e-5f;
                const float excess = resoEnv[(size_t) k] / ref;
                resoRed[(size_t) k] = (freq[(size_t) k] >= hpf && excess > 1.0f)
                                          ? juce::jmin (0.75f, (1.0f - 1.0f / excess) * depth * 1.5f) : 0.0f;
            }
        for (int c = 0; c < 2; ++c)
        {
            float x = b.getSample (c, i);
            for (size_t k = 0; k < (size_t) numReso; ++k)
                x -= resoRed[k] * resoBP[k].process (c, x);
            b.setSample (c, i, x);
        }
    }
}

void VoxAIAudioProcessor::processComps (juce::AudioBuffer<float>& b, int osIndex)
{
    const bool autoGain = get ("auto_gain") > 0.5f;
    juce::dsp::AudioBlock<float> block (b);
    auto& os = *osComp.os[osIndex];
    auto up = os.processSamplesUp (block);
    const double osr = sr * (2 << osIndex);
    auto* l = up.getChannelPointer (0);
    auto* r = up.getChannelPointer (1);
    const size_t n = up.getNumSamples();

    // FET (1176 style)
    {
        const float inGain = dbToGain (get ("fet_input"));
        const int ri = (int) get ("fet_ratio");
        const float ratios[5] = { 4, 8, 12, 20, 30 };
        const float slope = 1.0f - 1.0f / ratios[ri];
        const float atk = timeCoef (get ("fet_attack") * 0.001f, osr), rel = timeCoef (get ("fet_release") * 0.001f, osr);
        const float thresh = -18.0f, knee = 8.0f;
        const float inPow = AutoGain::power (up);
        float gr = 0;
        for (size_t i = 0; i < n; ++i)
        {
            const float xl = l[i] * inGain, xr = r[i] * inGain;
            const float peak = std::max (std::abs (xl), std::abs (xr));
            const float a = peak > fetEnv ? atk : rel;
            fetEnv = a * fetEnv + (1.0f - a) * peak;
            const float over = gainToDb (fetEnv) - thresh;
            float eff = 0;
            if (over > knee * 0.5f) eff = over;
            else if (over > -knee * 0.5f) eff = (over + knee * 0.5f) * (over + knee * 0.5f) / (2.0f * knee);
            gr = eff * slope;
            const float g = dbToGain (-gr);
            const float colour = juce::jmin (ri == 4 ? 0.6f : 0.35f, gr / 20.0f);
            float yl = xl * g, yr = xr * g;
            yl += colour * (std::tanh (2.0f * yl) * 0.5f - yl);
            yr += colour * (std::tanh (2.0f * yr) * 0.5f - yr);
            l[i] = yl; r[i] = yr;
        }
        fetGR = gr;
        agFet.apply (inPow, up, osr, autoGain);
    }

    // Optical (LA-2A style), program dependent two-stage release
    {
        const float thresh = -0.4f * get ("opto_peak");
        const float slope = 1.0f - 1.0f / (get ("opto_mode") < 0.5f ? 3.0f : 10.0f);
        const float rmsC = timeCoef (0.01f, osr);
        const float fa = timeCoef (0.01f, osr), fr = timeCoef (0.06f, osr);
        const float sa = timeCoef (0.25f, osr), sRel = timeCoef (0.6f + juce::jmin (3.0f, optoSlow * 0.4f), osr);
        const float inPow = AutoGain::power (up);
        float gr = 0;
        for (size_t i = 0; i < n; ++i)
        {
            const float sq = 0.5f * (l[i] * l[i] + r[i] * r[i]);
            optoRms = rmsC * optoRms + (1.0f - rmsC) * sq;
            const float over = gainToDb (std::sqrt (optoRms)) - thresh;
            const float target = over > 6.0f ? (over - 3.0f) * slope
                               : over > 0.0f ? over * over / 12.0f * slope : 0.0f;
            const float a1 = target > optoFast ? fa : fr;
            const float a2 = target > optoSlow ? sa : sRel;
            optoFast = a1 * optoFast + (1.0f - a1) * target;
            optoSlow = a2 * optoSlow + (1.0f - a2) * target;
            gr = std::max (optoFast, optoSlow);
            const float g = dbToGain (-gr);
            l[i] *= g; r[i] *= g;
        }
        optoGR = gr;
        agOpto.apply (inPow, up, osr, autoGain);
        up.multiplyBy (dbToGain (get ("opto_gain")));
    }
    os.processSamplesDown (block);
}

void VoxAIAudioProcessor::processDeEsserAir (juce::AudioBuffer<float>& b)
{
    deessHP.set (juce::IIRCoefficients::makeHighPass (sr, juce::jmin ((double) get ("de_freq"), sr * 0.45)));
    const float thresh = get ("de_thresh");
    const float atk = timeCoef (0.001f, sr), rel = timeCoef (0.06f, sr);
    float g = 1;
    for (int i = 0; i < b.getNumSamples(); ++i)
    {
        const float hl = deessHP.process (0, b.getSample (0, i));
        const float hr = deessHP.process (1, b.getSample (1, i));
        const float x = std::max (std::abs (hl), std::abs (hr));
        const float a = x > deessEnv ? atk : rel;
        deessEnv = a * deessEnv + (1.0f - a) * x;
        const float over = gainToDb (deessEnv) - thresh;
        g = over > 0 ? dbToGain (-juce::jmin (12.0f, over * 0.75f)) : 1.0f;
        b.setSample (0, i, b.getSample (0, i) - (1.0f - g) * hl);
        b.setSample (1, i, b.getSample (1, i) - (1.0f - g) * hr);
    }
    deessGR = -gainToDb (g);

    if (get ("air_on") < 0.5f) return;
    const float bands[3] = { 10000.0f, 16000.0f, 40000.0f };
    const int band = (int) get ("air_band");
    airShelf.set (juce::IIRCoefficients::makeHighShelf (sr, juce::jmin ((double) bands[band], sr * 0.45),
                                                        band == 2 ? 0.4 : 0.55, dbToGain (get ("air_gain"))));
    for (int c = 0; c < 2; ++c)
    {
        auto* d = b.getWritePointer (c);
        for (int i = 0; i < b.getNumSamples(); ++i) d[i] = airShelf.process (c, d[i]);
    }
}

//============================================================================== Parallel buses
void VoxAIAudioProcessor::processParallel (const juce::AudioBuffer<float>& src, int osIndex)
{
    const int n = src.getNumSamples();
    for (int c = 0; c < 2; ++c) parBus.copyFrom (c, 0, src, c, 0, n);
    juce::dsp::AudioBlock<float> block (parBus.getArrayOfWritePointers(), 2, (size_t) n);
    auto& os = *osPar.os[osIndex];
    auto up = os.processSamplesUp (block);
    const double osr = sr * (2 << osIndex);
    const float crush = get ("pc_crush") * 0.01f;
    const float thresh = -18.0f - 24.0f * crush;
    const float atk = timeCoef (get ("pc_attack") < 0.5f ? 0.0005f : 0.015f, osr), rel = timeCoef (0.09f, osr);
    const float makeup = dbToGain (crush * 14.0f);
    pcTone.set (juce::IIRCoefficients::makeHighShelf (osr, 3500.0, 0.707, dbToGain (get ("pc_tone") * 0.08f)));
    auto* l = up.getChannelPointer (0);
    auto* r = up.getChannelPointer (1);
    for (size_t i = 0; i < up.getNumSamples(); ++i)
    {
        const float peak = std::max (std::abs (l[i]), std::abs (r[i]));
        const float a = peak > pcEnv ? atk : rel;
        pcEnv = a * pcEnv + (1.0f - a) * peak;
        const float over = gainToDb (pcEnv) - thresh;
        const float g = (over > 0 ? dbToGain (-over * 0.9f) : 1.0f) * makeup;
        l[i] = pcTone.process (0, std::tanh (l[i] * g));
        r[i] = pcTone.process (1, std::tanh (r[i] * g));
    }
    os.processSamplesDown (block);
    if (get ("pc_on") > 0.5f)
        for (int c = 0; c < 2; ++c)
            fxSum.addFrom (c, 0, parBus, c, 0, n, get ("pc_send") * 0.01f);
}

void VoxAIAudioProcessor::processChorus (const juce::AudioBuffer<float>& src)
{
    const float send = get ("ch_on") > 0.5f ? get ("ch_send") * 0.01f : 0.0f;
    const float depth = get ("ch_depth") * 0.01f;
    const float width = get ("ch_width") * 0.01f;
    const int voices = get ("ch_voices") < 0.5f ? 2 : 4;
    const float inc = get ("ch_rate") / (float) sr;
    const int size = (int) chorusBuf[0].size();
    for (int i = 0; i < src.getNumSamples(); ++i)
    {
        chorusBuf[0][(size_t) chorusPos] = src.getSample (0, i) * send;
        chorusBuf[1][(size_t) chorusPos] = src.getSample (1, i) * send;
        float out[2] {};
        for (int v = 0; v < voices; ++v)
        {
            const float lfo = std::sin (juce::MathConstants<float>::twoPi * (chorusPhase + (float) v / (float) voices));
            const float delay = (float) sr * (0.012f + 0.004f * (float) v + 0.005f * depth * lfo);
            float pos = (float) chorusPos - delay;
            while (pos < 0) pos += (float) size;
            const int i0 = (int) pos % size;
            const float frac = pos - std::floor (pos);
            const float pan = 0.5f + ((v & 1) ? 0.5f : -0.5f) * width;
            const auto& buf = chorusBuf[(size_t) (v & 1)];
            const float s = buf[(size_t) i0] + frac * (buf[(size_t) ((i0 + 1) % size)] - buf[(size_t) i0]);
            out[0] += s * (1.0f - pan);
            out[1] += s * pan;
        }
        const float norm = 2.0f / (float) voices;
        float l = out[0] * norm, r = out[1] * norm;
        msChorus.process (l, r);
        fxSum.addSample (0, i, l);
        fxSum.addSample (1, i, r);
        chorusPos = (chorusPos + 1) % size;
        chorusPhase += inc;
        if (chorusPhase >= 1.0f) chorusPhase -= 1.0f;
    }
}

void VoxAIAudioProcessor::processDelay (const juce::AudioBuffer<float>& src, int osIndex, double bpm)
{
    const int n = src.getNumSamples();
    const float send = get ("dl_on") > 0.5f ? get ("dl_send") * 0.01f : 0.0f;
    for (int c = 0; c < 2; ++c)
    {
        delayBus.copyFrom (c, 0, src, c, 0, n);
        delayBus.applyGain (c, 0, n, send);
    }
    juce::dsp::AudioBlock<float> block (delayBus.getArrayOfWritePointers(), 2, (size_t) n);
    auto& os = *osDelay.os[osIndex];
    auto up = os.processSamplesUp (block);
    const double osr = sr * (2 << osIndex);

    const float beats[3] = { 1.0f, 0.75f, 0.5f };
    const int size = (int) delayBuf[0].size();
    const float target = juce::jlimit (1.0f, (float) size - 2.0f, (float) (osr * 60.0 / bpm) * beats[(int) get ("dl_time")]);
    if (delayTimeSmooth <= 0) delayTimeSmooth = target;
    const float smooth = timeCoef (0.15f, osr);
    const float fb = get ("dl_feedback") * 0.01f;
    const float drive = 1.0f + get ("dl_tape") * 0.03f;
    const bool ping = get ("dl_pingpong") > 0.5f;
    const float lpC = 1.0f - timeCoef (1.0f / (juce::MathConstants<float>::twoPi * get ("dl_filter")), osr);
    const float hpC = 1.0f - timeCoef (1.0f / (juce::MathConstants<float>::twoPi * 140.0f), osr);
    auto* l = up.getChannelPointer (0);
    auto* r = up.getChannelPointer (1);

    for (size_t i = 0; i < up.getNumSamples(); ++i)
    {
        delayTimeSmooth = smooth * delayTimeSmooth + (1.0f - smooth) * target;
        float pos = (float) delayPos - delayTimeSmooth;
        if (pos < 0) pos += (float) size;
        const int i0 = (int) pos % size, i1 = (i0 + 1) % size;
        const float frac = pos - std::floor (pos);
        float tap[2];
        for (int c = 0; c < 2; ++c)
        {
            const auto& buf = delayBuf[(size_t) c];
            float x = buf[(size_t) i0] + frac * (buf[(size_t) i1] - buf[(size_t) i0]);
            dlLp[c] += lpC * (x - dlLp[c]);
            dlHp[c] += hpC * (dlLp[c] - dlHp[c]);
            tap[c] = dlLp[c] - dlHp[c];
        }
        const float inL = ping ? 0.5f * (l[i] + r[i]) : l[i];
        const float inR = ping ? 0.0f : r[i];
        const float wl = inL + fb * (ping ? tap[1] : tap[0]);
        const float wr = inR + fb * (ping ? tap[0] : tap[1]);
        delayBuf[0][(size_t) delayPos] = std::tanh (wl * drive) / drive;
        delayBuf[1][(size_t) delayPos] = std::tanh (wr * drive) / drive;
        l[i] = tap[0]; r[i] = tap[1];
        delayPos = (delayPos + 1) % size;
    }
    os.processSamplesDown (block);

    const float duck = get ("dl_duck") * 0.01f;
    for (int i = 0; i < n; ++i)
    {
        float x = delayBus.getSample (0, i), y = delayBus.getSample (1, i);
        msDelay.process (x, y);
        const float g = 1.0f - 0.85f * duck * duckCurve[(size_t) i];
        fxSum.addSample (0, i, x * g);
        fxSum.addSample (1, i, y * g);
    }
}

void VoxAIAudioProcessor::processReverb (const juce::AudioBuffer<float>& src)
{
    const int n = src.getNumSamples();
    const float send = get ("rv_on") > 0.5f ? get ("rv_send") * 0.01f : 0.0f;
    preDelay.setDelay ((float) (get ("rv_predelay") * 0.001 * sr));
    for (int c = 0; c < 2; ++c)
        for (int i = 0; i < n; ++i)
        {
            preDelay.pushSample (c, src.getSample (c, i) * send);
            reverbBus.setSample (c, i, preDelay.popSample (c));
        }

    const int preset = (int) get ("rv_preset");
    const float decay = get ("rv_decay") * 0.01f, damp = get ("rv_damp") * 0.01f;
    const float roomBase[3] = { 0.30f, 0.70f, 0.55f };
    const float roomSpan[3] = { 0.40f, 0.27f, 0.35f };
    const float dampBase[3] = { 0.25f, 0.65f, 0.05f };
    juce::Reverb::Parameters p;
    p.roomSize = roomBase[preset] + roomSpan[preset] * decay;
    p.damping = juce::jlimit (0.0f, 1.0f, dampBase[preset] + 0.35f * damp);
    p.width = preset == 2 ? 0.85f : 1.0f;
    p.wetLevel = 0.33f;
    p.dryLevel = 0.0f;
    reverb.setParameters (p);
    reverb.processStereo (reverbBus.getWritePointer (0), reverbBus.getWritePointer (1), n);

    const float duck = get ("rv_duck") * 0.01f;
    for (int i = 0; i < n; ++i)
    {
        float l = reverbBus.getSample (0, i), r = reverbBus.getSample (1, i);
        msReverb.process (l, r);
        const float g = 1.0f - 0.85f * duck * duckCurve[(size_t) i];
        fxSum.addSample (0, i, l * g);
        fxSum.addSample (1, i, r * g);
    }
}

void VoxAIAudioProcessor::processClipper (juce::AudioBuffer<float>& b, int osIndex)
{
    juce::dsp::AudioBlock<float> block (b);
    auto& os = *osClip.os[osIndex];
    auto up = os.processSamplesUp (block);
    const float ceiling = dbToGain (-0.3f), knee = ceiling * 0.8f, range = ceiling - knee;
    for (size_t c = 0; c < up.getNumChannels(); ++c)
    {
        auto* d = up.getChannelPointer (c);
        for (size_t i = 0; i < up.getNumSamples(); ++i)
        {
            const float a = std::abs (d[i]);
            if (a > knee) d[i] = std::copysign (knee + range * std::tanh ((a - knee) / range), d[i]);
        }
    }
    os.processSamplesDown (block);
    for (int c = 0; c < b.getNumChannels(); ++c)
        juce::FloatVectorOperations::clip (b.getWritePointer (c), b.getReadPointer (c), -ceiling, ceiling, b.getNumSamples());
}

//============================================================================== AI LISTEN
void VoxAIAudioProcessor::run()
{
    while (! threadShouldExit())
    {
        if (listenState.load() == 2)
        {
            analyse();
            listenState = 3;
            triggerAsyncUpdate();
        }
        wait (50);
    }
}

void VoxAIAudioProcessor::analyse()
{
    constexpr int order = 13, size = 1 << order, hop = size / 2;
    juce::dsp::FFT fft (order);
    juce::dsp::WindowingFunction<float> window ((size_t) size, juce::dsp::WindowingFunction<float>::hann, false);
    std::vector<float> data ((size_t) size * 2);
    const int total = (int) capVoice.size();
    const float binHz = (float) sr / (float) size;

    std::array<double, 12> chroma {};
    std::vector<double> spectrum ((size_t) size / 2, 0.0);
    std::vector<float> levels;

    for (int start = 0; start + size <= total; start += hop)
    {
        if (threadShouldExit()) return;
        auto transform = [&] (const std::vector<float>& src)
        {
            std::fill (data.begin(), data.end(), 0.0f);
            std::copy (src.begin() + start, src.begin() + start + size, data.begin());
            window.multiplyWithWindowingTable (data.data(), (size_t) size);
            fft.performFrequencyOnlyForwardTransform (data.data());
        };
        auto addChroma = [&]
        {
            for (int k = (int) (55.0f / binHz); k < (int) (2000.0f / binHz); ++k)
            {
                if (data[(size_t) k] <= data[(size_t) (k - 1)] || data[(size_t) k] < data[(size_t) (k + 1)]) continue;
                const int midi = juce::roundToInt (69.0f + 12.0f * std::log2 ((float) k * binHz / 440.0f));
                chroma[(size_t) (((midi % 12) + 12) % 12)] += data[(size_t) k];
            }
        };

        double sq = 0;
        for (int i = start; i < start + size; ++i) sq += (double) capVoice[(size_t) i] * capVoice[(size_t) i];
        levels.push_back (gainToDb ((float) std::sqrt (sq / size)));

        transform (capVoice);
        for (int k = 0; k < size / 2; ++k) spectrum[(size_t) k] += (double) data[(size_t) k] * data[(size_t) k];
        if (! capHasBeat) addChroma();
        else { transform (capBeat); addChroma(); }
    }
    if (levels.empty()) return;

    std::sort (levels.begin(), levels.end());
    const float floorDb = levels[levels.size() / 10];
    const float loudDb = levels[(levels.size() * 9) / 10];
    analysisResult.clear();
    if (loudDb < -60.0f) return;   // silence: keep current settings

    // Krumhansl-Schmuckler key finding
    const double major[12] = { 6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88 };
    const double minor[12] = { 6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17 };
    int bestRoot = 0; bool bestMinor = true; double bestScore = -2;
    for (int mode = 0; mode < 2; ++mode)
    {
        const double* prof = mode == 0 ? minor : major;
        for (int root = 0; root < 12; ++root)
        {
            double mx = 0, my = 0;
            for (int i = 0; i < 12; ++i) { mx += chroma[(size_t) i] / 12.0; my += prof[i] / 12.0; }
            double num = 0, dx = 0, dy = 0;
            for (int i = 0; i < 12; ++i)
            {
                const double x = chroma[(size_t) ((i + root) % 12)] - mx, y = prof[i] - my;
                num += x * y; dx += x * x; dy += y * y;
            }
            const double score = num / std::sqrt (dx * dy + 1.0e-12);
            if (score > bestScore) { bestScore = score; bestRoot = root; bestMinor = mode == 0; }
        }
    }

    auto bandDb = [&] (float lo, float hi)
    {
        double s = 0; int c = 0;
        for (int k = juce::jmax (1, (int) (lo / binHz)); k < juce::jmin (size / 2, (int) (hi / binHz)); ++k)
        {
            s += spectrum[(size_t) k]; ++c;
        }
        return (float) (10.0 * std::log10 (s / juce::jmax (1, c) + 1.0e-12));
    };
    const float mid = bandDb (500, 2000);
    const float mud = bandDb (200, 500) - mid;
    const float presence = bandDb (2000, 5000) - mid;
    const float sib = bandDb (5000, 10000) - mid;
    const float air = bandDb (10000, 18000) - mid;

    float resoFreq = 1000.0f, resoAmount = 0;
    for (float f = 250.0f; f < 5000.0f; f *= 1.06f)
    {
        const float peak = bandDb (f * 0.96f, f * 1.04f) - bandDb (f * 0.7f, f * 1.4f);
        if (peak > resoAmount) { resoAmount = peak; resoFreq = f; }
    }

    const float amt = get ("ai_intensity") * 0.01f;
    const int style = (int) get ("style");
    const bool urban = style == 1, podcast = style == 2;
    auto put = [this] (const char* id, float v) { analysisResult.push_back ({ id, v }); };

    if (get ("key_lock") > 0.5f)
    {
        put ("key_root", (float) bestRoot);
        put ("key_scale", bestMinor ? 0.0f : 1.0f);
    }
    put ("gate_thresh", juce::jlimit (-70.0f, -35.0f, floorDb + 8.0f));
    put ("gate_reduction", (podcast ? 24.0f : 12.0f) * amt);
    put ("pre_gain", juce::jlimit (-12.0f, 18.0f, (-10.0f - loudDb) * 0.7f));
    put ("pre_hpf", podcast ? 90.0f : urban ? 85.0f : 75.0f);
    put ("pre_type", urban ? 1.0f : 0.0f);
    put ("pre_drive", (urban ? 55.0f : podcast ? 15.0f : 35.0f) * amt);
    put ("eq1_gain", (podcast ? 1.5f : 0.0f) * amt);
    put ("eq2_freq", 350.0f);
    put ("eq2_gain", -juce::jlimit (0.0f, 6.0f, mud * 0.5f) * amt);
    put ("eq3_freq", juce::jlimit (800.0f, 6000.0f, resoFreq));
    put ("eq3_gain", -juce::jlimit (0.0f, 5.0f, resoAmount - 3.0f) * amt);
    put ("eq3_q", 4.0f);
    put ("eq4_gain", juce::jlimit (-3.0f, 4.0f, (-10.0f - presence) * 0.3f) * amt);
    put ("reso_depth", juce::jlimit (15.0f, 80.0f, 20.0f + resoAmount * 6.0f) * amt);
    put ("fet_input", (urban ? 16.0f : podcast ? 8.0f : 12.0f) * amt);
    put ("fet_ratio", urban ? 1.0f : 0.0f);
    put ("opto_peak", (podcast ? 70.0f : 55.0f) * amt);
    put ("de_thresh", juce::jlimit (-45.0f, -15.0f, loudDb - 8.0f - juce::jmax (0.0f, sib + 12.0f) * amt));
    put ("air_gain", juce::jlimit (0.0f, 7.0f, (-18.0f - air) * 0.25f + (podcast ? 1.0f : 3.0f)) * amt);
    put ("pitch_center", podcast ? 0.0f : urban ? 100.0f : 40.0f + 50.0f * amt);
    put ("pitch_drift", podcast ? 0.0f : urban ? 70.0f * amt : 30.0f * amt);
    put ("pc_send", (urban ? 35.0f : podcast ? 8.0f : 25.0f) * amt);
    put ("ch_send", (urban ? 12.0f : podcast ? 0.0f : 18.0f) * amt);
    put ("dl_time", urban ? 1.0f : 0.0f);
    put ("dl_send", (urban ? 25.0f : podcast ? 0.0f : 18.0f) * amt);
    put ("rv_preset", urban ? 1.0f : podcast ? 0.0f : 2.0f);
    put ("rv_send", (urban ? 20.0f : podcast ? 5.0f : 28.0f) * amt);
}

void VoxAIAudioProcessor::setParam (const juce::String& id, float value)
{
    if (auto* p = apvts.getParameter (id))
    {
        p->beginChangeGesture();
        p->setValueNotifyingHost (p->convertTo0to1 (value));
        p->endChangeGesture();
    }
}

void VoxAIAudioProcessor::handleAsyncUpdate()
{
    setLatencySamples (latencyToReport.load());
    if (listenState.load() == 3)
    {
        for (const auto& r : analysisResult) setParam (r.first, r.second);
        setParam ("ai_listen", 0.0f);
        listenState = 0;
    }
}

//============================================================================== State / editor
void VoxAIAudioProcessor::getStateInformation (juce::MemoryBlock& dest)
{
    auto state = apvts.copyState();
    state.removeChild (state.getChildWithName ("BLOBS"), nullptr);
    state.appendChild (pitch.toValueTree(), nullptr);
    if (auto xml = state.createXml()) copyXmlToBinary (*xml, dest);
}

void VoxAIAudioProcessor::setStateInformation (const void* data, int bytes)
{
    if (auto xml = getXmlFromBinary (data, bytes))
    {
        auto state = juce::ValueTree::fromXml (*xml);
        if (! state.hasType (apvts.state.getType())) return;
        pitch.fromValueTree (state.getChildWithName ("BLOBS"));
        apvts.replaceState (state);
        setParam ("ai_listen", 0.0f);
    }
}

juce::AudioProcessorEditor* VoxAIAudioProcessor::createEditor()
{
   #if VOXAI_HAS_EDITOR
    return new VoxAIAudioProcessorEditor (*this);
   #else
    return new juce::GenericAudioProcessorEditor (*this);
   #endif
}

juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter() { return new VoxAIAudioProcessor(); }
'''

FILES["Source/CustomLookAndFeel.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "BinaryData.h"

class VoxLookAndFeel : public juce::LookAndFeel_V4
{
public:
    VoxLookAndFeel()
    {
        auto rawKnob = juce::ImageCache::getFromMemory (BinaryData::knob_png, BinaryData::knob_pngSize);
        if (rawKnob.isValid())
        {
            knobImg = juce::Image (juce::Image::ARGB, rawKnob.getWidth(), rawKnob.getHeight(), true);
            juce::Graphics g (knobImg);
            juce::Path circle;
            float pad = rawKnob.getWidth() * 0.08f;
            circle.addEllipse (pad, pad, rawKnob.getWidth() - pad * 2.0f, rawKnob.getHeight() - pad * 2.0f);
            g.reduceClipRegion (circle);
            g.drawImageAt (rawKnob, 0, 0);
        }
        setColour (juce::ComboBox::backgroundColourId, juce::Colour (0xff12151a));
        setColour (juce::ComboBox::textColourId, juce::Colour (0xff00d4ff));
        setColour (juce::ComboBox::outlineColourId, juce::Colour (0xff2e3642));
        setColour (juce::PopupMenu::backgroundColourId, juce::Colour (0xff181c22));
        setColour (juce::PopupMenu::textColourId, juce::Colours::white);
        setColour (juce::PopupMenu::highlightedBackgroundColourId, juce::Colour (0xff0088aa));
    }

    void drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height,
                           float sliderPos, const float rotaryStartAngle,
                           const float rotaryEndAngle, juce::Slider& slider) override
    {
        auto bounds = juce::Rectangle<float> ((float) x, (float) y, (float) width, (float) height).reduced (2.0f);
        auto radius = juce::jmin (bounds.getWidth(), bounds.getHeight()) / 2.0f;
        auto centre = bounds.getCentre();
        auto angle = rotaryStartAngle + sliderPos * (rotaryEndAngle - rotaryStartAngle);

        auto accent = slider.findColour (juce::Slider::rotarySliderFillColourId);
        if (accent.isTransparent()) accent = juce::Colour (0xff00d4ff);

        // Arco LED de valor
        juce::Path bgArc, valArc;
        float arcR = radius + 2.5f;
        bgArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, rotaryEndAngle, true);
        valArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, angle, true);
        g.setColour (juce::Colour (0x55000000));
        g.strokePath (bgArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
        g.setColour (accent);
        g.strokePath (valArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));

        // Sombra proyectada
        g.setColour (juce::Colour (0xaa000000));
        g.fillEllipse (centre.x - radius + 2.0f, centre.y - radius + 4.0f, radius * 2.0f, radius * 2.0f);

        if (knobImg.isValid())
        {
            float scale = (radius * 2.15f) / (float) knobImg.getWidth();
            auto transform = juce::AffineTransform::translation (-knobImg.getWidth() * 0.5f, -knobImg.getHeight() * 0.5f)
                                 .scaled (scale)
                                 .rotated (angle)
                                 .translated (centre.x, centre.y);
            g.drawImageTransformed (knobImg, transform, false);
        }
        else
        {
            juce::ColourGradient grad (juce::Colour (0xff555b65), centre.x - radius * 0.4f, centre.y - radius * 0.4f,
                                       juce::Colour (0xff1a1d22), centre.x + radius, centre.y + radius, true);
            g.setGradientFill (grad);
            g.fillEllipse (centre.x - radius, centre.y - radius, radius * 2.0f, radius * 2.0f);
        }

        // Indicador luminoso
        juce::Path pointer;
        pointer.addRoundedRectangle (-1.5f, -radius * 0.82f, 3.0f, radius * 0.38f, 1.5f);
        g.setColour (accent.brighter (0.4f));
        g.fillPath (pointer, juce::AffineTransform::rotation (angle).translated (centre.x, centre.y));
    }
void drawToggleButton (juce::Graphics& g, juce::ToggleButton& b, bool hover, bool) override
    {
        auto r = b.getLocalBounds().toFloat().reduced (1.0f);
        bool on = b.getToggleState();
        auto col = b.findColour (juce::ToggleButton::tickColourId);
        if (col.isTransparent()) col = juce::Colour (0xff00d4ff);

        g.setColour (on ? col.withAlpha (0.28f) : juce::Colour (0xff15181e));
        g.fillRoundedRectangle (r, 4.0f);
        g.setColour (on ? col : juce::Colour (0xff38404c).brighter (hover ? 0.2f : 0.0f));
        g.drawRoundedRectangle (r, 4.0f, 1.3f);

        g.setColour (on ? juce::Colours::white : juce::Colour (0xff9aa4b2));
        g.setFont (juce::FontOptions (11.0f, juce::Font::bold));
        g.drawFittedText (b.getButtonText(), b.getLocalBounds(), juce::Justification::centred, 1);
    }

private:
    juce::Image knobImg;
};
'''

FILES["Source/PluginEditor.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "PluginProcessor.h"
#include "CustomLookAndFeel.h"

class VoxAIAudioProcessorEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit VoxAIAudioProcessorEditor (VoxAIAudioProcessor&);
    ~VoxAIAudioProcessorEditor() override;

    void paint (juce::Graphics&) override;
    void resized() override;
    void mouseDown (const juce::MouseEvent&) override;
    void mouseDrag (const juce::MouseEvent&) override;

private:
    void timerCallback() override;
    void addKnob (juce::Slider& s, const juce::String& paramID, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addToggle (juce::ToggleButton& b, const juce::String& paramID, const juce::String& text, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addChoice (juce::ComboBox& c, const juce::String& paramID, const juce::StringArray& items);

    void drawVUMeter (juce::Graphics& g, juce::Rectangle<float> area, float grDb, const juce::String& label);
    void drawMelodyneEditor (juce::Graphics& g, juce::Rectangle<float> area);
    void drawSpectralEQ (juce::Graphics& g, juce::Rectangle<float> area);

    VoxAIAudioProcessor& processor;
    VoxLookAndFeel lnf;
    juce::Image bgImage;

    using SliderAtt = juce::AudioProcessorValueTreeState::SliderAttachment;
    using ButtonAtt = juce::AudioProcessorValueTreeState::ButtonAttachment;
    using ComboAtt  = juce::AudioProcessorValueTreeState::ComboBoxAttachment;

    std::vector<std::unique_ptr<SliderAtt>> sliderAtts;
    std::vector<std::unique_ptr<ButtonAtt>> buttonAtts;
    std::vector<std::unique_ptr<ComboAtt>>  comboAtts;

    // Top bar
    juce::ToggleButton btnAiListen, btnBypass, btnAutoGain, btnSidechain;
    juce::Slider sldAiIntensity, sldOutputTrim, sldMix;
    juce::ComboBox cmbStyle, cmbOversampling;

    // Pitch / Melodyne bar
    juce::Slider sldPitchCenter, sldPitchDrift, sldFormant;
    juce::ToggleButton btnAutoSnap, btnKeyLock;
    juce::ComboBox cmbKeyRoot, cmbKeyScale;

    // 1. Gate
    juce::Slider sldGateThresh, sldGateRed;
    juce::ToggleButton btnGateAuto;

    // 2. Preamp
    juce::Slider sldPreGain, sldPreHpf, sldPreDrive;
    juce::ComboBox cmbPreType;

    // 3. Surgical EQ
    juce::Slider sldEq1G, sldEq2G, sldEq3G, sldEq4G;

    // 4. Reso-Soothe
    juce::ToggleButton btnResoOn;
    juce::Slider sldResoDepth, sldResoSharp, sldResoSelect, sldResoSpeed;

    // 5. FET Comp
    juce::Slider sldFetIn, sldFetAtt, sldFetRel;
    juce::ComboBox cmbFetRatio;

    // 6. Optical Comp
    juce::Slider sldOptoPeak, sldOptoGain;
    juce::ComboBox cmbOptoMode;

    // 7. De-Esser + Air
    juce::Slider sldDeThresh, sldDeFreq, sldAirGain;
    juce::ComboBox cmbAirBand;
    juce::ToggleButton btnAirOn;

    // Parallel Busses
    juce::ToggleButton btnPcOn, btnChOn, btnDlOn, btnDlPing, btnRvOn;
    juce::Slider sldPcCrush, sldPcTone, sldPcSend;
    juce::ComboBox cmbPcAtt;

    juce::Slider sldChRate, sldChDepth, sldChWidth, sldChSend;
    juce::ComboBox cmbChVoices;

    juce::ComboBox cmbDlTime;
    juce::Slider sldDlFb, sldDlTape, sldDlFilter, sldDlDuck, sldDlSend;
[29/12/2026 16:30] Abraham Mendoza: juce::ComboBox cmbRvPreset;
    juce::Slider sldRvDecay, sldRvDamp, sldRvPre, sldRvDuck, sldRvSend;

    float smoothIn = 0.0f, smoothOut = 0.0f, smoothFetGR = 0.0f, smoothOptoGR = 0.0f;
    int draggedBlob = -1;
    float dragStartPitch = 0.0f;
    juce::Rectangle<float> pitchArea { 38.0f, 118.0f, 1204.0f, 185.0f };
    juce::Rectangle<float> eqArea    { 38.0f, 345.0f, 240.0f, 210.0f };

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessorEditor)
};
'''

FILES["Source/PluginEditor.cpp"] = r'''#include "PluginEditor.h"

VoxAIAudioProcessorEditor::VoxAIAudioProcessorEditor (VoxAIAudioProcessor& p)
    : AudioProcessorEditor (&p), processor (p)
{
    setLookAndFeel (&lnf);
    bgImage = juce::ImageCache::getFromMemory (BinaryData::background_png, BinaryData::background_pngSize);

    auto cyan  = juce::Colour (0xff00d4ff);
    auto amber = juce::Colour (0xffff9500);
    auto red   = juce::Colour (0xffff3b30);

    // Top bar
    addToggle (btnAiListen, "ai_listen", "AI LISTEN", cyan);
    btnAiListen.onClick = [this] { if (btnAiListen.getToggleState()) processor.startListening(); };
    addKnob   (sldAiIntensity, "ai_intensity", cyan);
    addChoice (cmbStyle, "style", { "Pop / Modern", "Urban / Trap", "Podcast / Voice" });
    addKnob   (sldOutputTrim, "output_trim", amber);
    addToggle (btnAutoGain, "auto_gain", "AUTO GAIN", cyan);
    addToggle (btnBypass, "bypass", "BYPASS", red);
    addKnob   (sldMix, "mix", cyan);
    addToggle (btnSidechain, "sidechain_on", "SIDECHAIN", cyan);
    addChoice (cmbOversampling, "oversampling", { "2x OS", "4x OS" });

    // Melodyne / Pitch controls
    addKnob   (sldPitchCenter, "pitch_center", amber);
    addKnob   (sldPitchDrift, "pitch_drift", amber);
    addKnob   (sldFormant, "formant", cyan);
    addToggle (btnAutoSnap, "auto_snap", "AUTO-SNAP", cyan);
'''


FILES["Source/CustomLookAndFeel.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "BinaryData.h"

class VoxLookAndFeel : public juce::LookAndFeel_V4
{
public:
    VoxLookAndFeel()
    {
        auto rawKnob = juce::ImageCache::getFromMemory (BinaryData::knob_png, BinaryData::knob_pngSize);
        if (rawKnob.isValid())
        {
            knobImg = juce::Image (juce::Image::ARGB, rawKnob.getWidth(), rawKnob.getHeight(), true);
            juce::Graphics g (knobImg);
            juce::Path circle;
            float pad = rawKnob.getWidth() * 0.08f;
            circle.addEllipse (pad, pad, rawKnob.getWidth() - pad * 2.0f, rawKnob.getHeight() - pad * 2.0f);
            g.reduceClipRegion (circle);
            g.drawImageAt (rawKnob, 0, 0);
        }
        setColour (juce::ComboBox::backgroundColourId, juce::Colour (0xff12151a));
        setColour (juce::ComboBox::textColourId, juce::Colour (0xff00d4ff));
        setColour (juce::ComboBox::outlineColourId, juce::Colour (0xff2e3642));
        setColour (juce::PopupMenu::backgroundColourId, juce::Colour (0xff181c22));
        setColour (juce::PopupMenu::textColourId, juce::Colours::white);
        setColour (juce::PopupMenu::highlightedBackgroundColourId, juce::Colour (0xff0088aa));
    }

    void drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height,
                           float sliderPos, const float rotaryStartAngle,
                           const float rotaryEndAngle, juce::Slider& slider) override
    {
        auto bounds = juce::Rectangle<float> ((float) x, (float) y, (float) width, (float) height).reduced (2.0f);
        auto radius = juce::jmin (bounds.getWidth(), bounds.getHeight()) / 2.0f;
        auto centre = bounds.getCentre();
        auto angle = rotaryStartAngle + sliderPos * (rotaryEndAngle - rotaryStartAngle);

        auto accent = slider.findColour (juce::Slider::rotarySliderFillColourId);
        if (accent.isTransparent()) accent = juce::Colour (0xff00d4ff);

        // Arco LED de valor
        juce::Path bgArc, valArc;
        float arcR = radius + 2.5f;
        bgArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, rotaryEndAngle, true);
        valArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, angle, true);
        g.setColour (juce::Colour (0x55000000));
        g.strokePath (bgArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
        g.setColour (accent);
        g.strokePath (valArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));

        // Sombra proyectada
        g.setColour (juce::Colour (0xaa000000));
        g.fillEllipse (centre.x - radius + 2.0f, centre.y - radius + 4.0f, radius * 2.0f, radius * 2.0f);

        if (knobImg.isValid())
        {
            float scale = (radius * 2.15f) / (float) knobImg.getWidth();
            auto transform = juce::AffineTransform::translation (-knobImg.getWidth() * 0.5f, -knobImg.getHeight() * 0.5f)
                                 .scaled (scale)
                                 .rotated (angle)
                                 .translated (centre.x, centre.y);
            g.drawImageTransformed (knobImg, transform, false);
        }
        else
        {
            juce::ColourGradient grad (juce::Colour (0xff555b65), centre.x - radius * 0.4f, centre.y - radius * 0.4f,
                                       juce::Colour (0xff1a1d22), centre.x + radius, centre.y + radius, true);
            g.setGradientFill (grad);
            g.fillEllipse (centre.x - radius, centre.y - radius, radius * 2.0f, radius * 2.0f);
        }

        // Indicador luminoso
        juce::Path pointer;
        pointer.addRoundedRectangle (-1.5f, -radius * 0.82f, 3.0f, radius * 0.38f, 1.5f);
        g.setColour (accent.brighter (0.4f));
        g.fillPath (pointer, juce::AffineTransform::rotation (angle).translated (centre.x, centre.y));
    }
void drawToggleButton (juce::Graphics& g, juce::ToggleButton& b, bool hover, bool) override
    {
        auto r = b.getLocalBounds().toFloat().reduced (1.0f);
        bool on = b.getToggleState();
        auto col = b.findColour (juce::ToggleButton::tickColourId);
        if (col.isTransparent()) col = juce::Colour (0xff00d4ff);

        g.setColour (on ? col.withAlpha (0.28f) : juce::Colour (0xff15181e));
        g.fillRoundedRectangle (r, 4.0f);
        g.setColour (on ? col : juce::Colour (0xff38404c).brighter (hover ? 0.2f : 0.0f));
        g.drawRoundedRectangle (r, 4.0f, 1.3f);

        g.setColour (on ? juce::Colours::white : juce::Colour (0xff9aa4b2));
        g.setFont (juce::FontOptions (11.0f, juce::Font::bold));
        g.drawFittedText (b.getButtonText(), b.getLocalBounds(), juce::Justification::centred, 1);
    }

private:
    juce::Image knobImg;
};
'''

FILES["Source/PluginEditor.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "PluginProcessor.h"
#include "CustomLookAndFeel.h"

class VoxAIAudioProcessorEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit VoxAIAudioProcessorEditor (VoxAIAudioProcessor&);
    ~VoxAIAudioProcessorEditor() override;

    void paint (juce::Graphics&) override;
    void resized() override;
    void mouseDown (const juce::MouseEvent&) override;
    void mouseDrag (const juce::MouseEvent&) override;

private:
    void timerCallback() override;
    void addKnob (juce::Slider& s, const juce::String& paramID, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addToggle (juce::ToggleButton& b, const juce::String& paramID, const juce::String& text, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addChoice (juce::ComboBox& c, const juce::String& paramID, const juce::StringArray& items);

    void drawVUMeter (juce::Graphics& g, juce::Rectangle<float> area, float grDb, const juce::String& label);
    void drawMelodyneEditor (juce::Graphics& g, juce::Rectangle<float> area);
    void drawSpectralEQ (juce::Graphics& g, juce::Rectangle<float> area);

    VoxAIAudioProcessor& processor;
    VoxLookAndFeel lnf;
    juce::Image bgImage;

    using SliderAtt = juce::AudioProcessorValueTreeState::SliderAttachment;
    using ButtonAtt = juce::AudioProcessorValueTreeState::ButtonAttachment;
    using ComboAtt  = juce::AudioProcessorValueTreeState::ComboBoxAttachment;

    std::vector<std::unique_ptr<SliderAtt>> sliderAtts;
    std::vector<std::unique_ptr<ButtonAtt>> buttonAtts;
    std::vector<std::unique_ptr<ComboAtt>>  comboAtts;

    // Top bar
    juce::ToggleButton btnAiListen, btnBypass, btnAutoGain, btnSidechain;
    juce::Slider sldAiIntensity, sldOutputTrim, sldMix;
    juce::ComboBox cmbStyle, cmbOversampling;

    // Pitch / Melodyne bar
    juce::Slider sldPitchCenter, sldPitchDrift, sldFormant;
    juce::ToggleButton btnAutoSnap, btnKeyLock;
    juce::ComboBox cmbKeyRoot, cmbKeyScale;

    // 1. Gate
    juce::Slider sldGateThresh, sldGateRed;
    juce::ToggleButton btnGateAuto;

    // 2. Preamp
    juce::Slider sldPreGain, sldPreHpf, sldPreDrive;
    juce::ComboBox cmbPreType;

    // 3. Surgical EQ
    juce::Slider sldEq1G, sldEq2G, sldEq3G, sldEq4G;

    // 4. Reso-Soothe
    juce::ToggleButton btnResoOn;
    juce::Slider sldResoDepth, sldResoSharp, sldResoSelect, sldResoSpeed;

    // 5. FET Comp
    juce::Slider sldFetIn, sldFetAtt, sldFetRel;
    juce::ComboBox cmbFetRatio;

    // 6. Optical Comp
    juce::Slider sldOptoPeak, sldOptoGain;
    juce::ComboBox cmbOptoMode;

    // 7. De-Esser + Air
    juce::Slider sldDeThresh, sldDeFreq, sldAirGain;
    juce::ComboBox cmbAirBand;
    juce::ToggleButton btnAirOn;

    // Parallel Busses
    juce::ToggleButton btnPcOn, btnChOn, btnDlOn, btnDlPing, btnRvOn;
    juce::Slider sldPcCrush, sldPcTone, sldPcSend;
    juce::ComboBox cmbPcAtt;

    juce::Slider sldChRate, sldChDepth, sldChWidth, sldChSend;
    juce::ComboBox cmbChVoices;

    juce::ComboBox cmbDlTime;
    juce::Slider sldDlFb, sldDlTape, sldDlFilter, sldDlDuck, sldDlSend;
 juce::ComboBox cmbRvPreset;
    juce::Slider sldRvDecay, sldRvDamp, sldRvPre, sldRvDuck, sldRvSend;

    float smoothIn = 0.0f, smoothOut = 0.0f, smoothFetGR = 0.0f, smoothOptoGR = 0.0f;
    int draggedBlob = -1;
    float dragStartPitch = 0.0f;
    juce::Rectangle<float> pitchArea { 38.0f, 118.0f, 1204.0f, 185.0f };
    juce::Rectangle<float> eqArea    { 38.0f, 345.0f, 240.0f, 210.0f };

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessorEditor)
};
'''

FILES["Source/PluginEditor.cpp"] = r'''#include "PluginEditor.h"

VoxAIAudioProcessorEditor::VoxAIAudioProcessorEditor (VoxAIAudioProcessor& p)
    : AudioProcessorEditor (&p), processor (p)
{
    setLookAndFeel (&lnf);
    bgImage = juce::ImageCache::getFromMemory (BinaryData::background_png, BinaryData::background_pngSize);

    auto cyan  = juce::Colour (0xff00d4ff);
    auto amber = juce::Colour (0xffff9500);
    auto red   = juce::Colour (0xffff3b30);

    // Top bar
    addToggle (btnAiListen, "ai_listen", "AI LISTEN", cyan);
    btnAiListen.onClick = [this] { if (btnAiListen.getToggleState()) processor.startListening(); };
    addKnob   (sldAiIntensity, "ai_intensity", cyan);
    addChoice (cmbStyle, "style", { "Pop / Modern", "Urban / Trap", "Podcast / Voice" });
    addKnob   (sldOutputTrim, "output_trim", amber);
    addToggle (btnAutoGain, "auto_gain", "AUTO GAIN", cyan);
    addToggle (btnBypass, "bypass", "BYPASS", red);
    addKnob   (sldMix, "mix", cyan);
    addToggle (btnSidechain, "sidechain_on", "SIDECHAIN", cyan);
    addChoice (cmbOversampling, "oversampling", { "2x OS", "4x OS" });

    // Melodyne / Pitch controls
    addKnob   (sldPitchCenter, "pitch_center", amber);
    addKnob   (sldPitchDrift, "pitch_drift", amber);
    addKnob   (sldFormant, "formant", cyan);
    addToggle (btnAutoSnap, "auto_snap", "AUTO-SNAP", cyan);
    '''
FILES["Source/CustomLookAndFeel.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "BinaryData.h"

class VoxLookAndFeel : public juce::LookAndFeel_V4
{
public:
    VoxLookAndFeel()
    {
        auto rawKnob = juce::ImageCache::getFromMemory (BinaryData::knob_png, BinaryData::knob_pngSize);
        if (rawKnob.isValid())
        {
            knobImg = juce::Image (juce::Image::ARGB, rawKnob.getWidth(), rawKnob.getHeight(), true);
            juce::Graphics g (knobImg);
            juce::Path circle;
            float pad = rawKnob.getWidth() * 0.08f;
            circle.addEllipse (pad, pad, rawKnob.getWidth() - pad * 2.0f, rawKnob.getHeight() - pad * 2.0f);
            g.reduceClipRegion (circle);
            g.drawImageAt (rawKnob, 0, 0);
        }
        setColour (juce::ComboBox::backgroundColourId, juce::Colour (0xff12151a));
        setColour (juce::ComboBox::textColourId, juce::Colour (0xff00d4ff));
        setColour (juce::ComboBox::outlineColourId, juce::Colour (0xff2e3642));
        setColour (juce::PopupMenu::backgroundColourId, juce::Colour (0xff181c22));
        setColour (juce::PopupMenu::textColourId, juce::Colours::white);
        setColour (juce::PopupMenu::highlightedBackgroundColourId, juce::Colour (0xff0088aa));
    }

    void drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height,
                           float sliderPos, const float rotaryStartAngle,
                           const float rotaryEndAngle, juce::Slider& slider) override
    {
        auto bounds = juce::Rectangle<float> ((float) x, (float) y, (float) width, (float) height).reduced (2.0f);
        auto radius = juce::jmin (bounds.getWidth(), bounds.getHeight()) / 2.0f;
        auto centre = bounds.getCentre();
        auto angle = rotaryStartAngle + sliderPos * (rotaryEndAngle - rotaryStartAngle);
        auto accent = slider.findColour (juce::Slider::rotarySliderFillColourId);
        if (accent.isTransparent()) accent = juce::Colour (0xff00d4ff);

        juce::Path bgArc, valArc;
        float arcR = radius + 2.5f;
        bgArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, rotaryEndAngle, true);
        valArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, angle, true);
        g.setColour (juce::Colour (0x55000000));
        g.strokePath (bgArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
        g.setColour (accent);
        g.strokePath (valArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));

        g.setColour (juce::Colour (0xaa000000));
        g.fillEllipse (centre.x - radius + 2.0f, centre.y - radius + 4.0f, radius * 2.0f, radius * 2.0f);

        if (knobImg.isValid())
        {
            float scale = (radius * 2.15f) / (float) knobImg.getWidth();
            auto transform = juce::AffineTransform::translation (-knobImg.getWidth() * 0.5f, -knobImg.getHeight() * 0.5f)
                                 .scaled (scale).rotated (angle).translated (centre.x, centre.y);
            g.drawImageTransformed (knobImg, transform, false);
        }
        else
        {
            juce::ColourGradient grad (juce::Colour (0xff555b65), centre.x - radius * 0.4f, centre.y - radius * 0.4f,
                                       juce::Colour (0xff1a1d22), centre.x + radius, centre.y + radius, true);
            g.setGradientFill (grad);
            g.fillEllipse (centre.x - radius, centre.y - radius, radius * 2.0f, radius * 2.0f);
        }

        juce::Path pointer;
        pointer.addRoundedRectangle (-1.5f, -radius * 0.82f, 3.0f, radius * 0.38f, 1.5f);
        g.setColour (accent.brighter (0.4f));
        g.fillPath (pointer, juce::AffineTransform::rotation (angle).translated (centre.x, centre.y));
    }
void drawToggleButton (juce::Graphics& g, juce::ToggleButton& b, bool hover, bool) override
    {
        auto r = b.getLocalBounds().toFloat().reduced (1.0f);
        bool on = b.getToggleState();
        auto col = b.findColour (juce::ToggleButton::tickColourId);
        if (col.isTransparent()) col = juce::Colour (0xff00d4ff);

        g.setColour (on ? col.withAlpha (0.28f) : juce::Colour (0xff15181e));
        g.fillRoundedRectangle (r, 4.0f);
        g.setColour (on ? col : juce::Colour (0xff38404c).brighter (hover ? 0.2f : 0.0f));
        g.drawRoundedRectangle (r, 4.0f, 1.3f);
        g.setColour (on ? juce::Colours::white : juce::Colour (0xff9aa4b2));
        g.setFont (juce::FontOptions (11.0f, juce::Font::bold));
        g.drawFittedText (b.getButtonText(), b.getLocalBounds(), juce::Justification::centred, 1);
    }

private:
    juce::Image knobImg;
};
'''

FILES["Source/PluginEditor.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "PluginProcessor.h"
#include "CustomLookAndFeel.h"

class VoxAIAudioProcessorEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit VoxAIAudioProcessorEditor (VoxAIAudioProcessor&);
    ~VoxAIAudioProcessorEditor() override;
    void paint (juce::Graphics&) override;
    void resized() override;
    void mouseDown (const juce::MouseEvent&) override;
    void mouseDrag (const juce::MouseEvent&) override;

private:
    void timerCallback() override;
    void addKnob (juce::Slider& s, const juce::String& paramID, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addToggle (juce::ToggleButton& b, const juce::String& paramID, const juce::String& text, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addChoice (juce::ComboBox& c, const juce::String& paramID, const juce::StringArray& items);
    void drawVUMeter (juce::Graphics& g, juce::Rectangle<float> area, float grDb, const juce::String& label);
    void drawMelodyneEditor (juce::Graphics& g, juce::Rectangle<float> area);
    void drawSpectralEQ (juce::Graphics& g, juce::Rectangle<float> area);

    VoxAIAudioProcessor& processor;
    VoxLookAndFeel lnf;
    juce::Image bgImage;

    using SliderAtt = juce::AudioProcessorValueTreeState::SliderAttachment;
    using ButtonAtt = juce::AudioProcessorValueTreeState::ButtonAttachment;
    using ComboAtt  = juce::AudioProcessorValueTreeState::ComboBoxAttachment;
    std::vector<std::unique_ptr<SliderAtt>> sliderAtts;
    std::vector<std::unique_ptr<ButtonAtt>> buttonAtts;
    std::vector<std::unique_ptr<ComboAtt>>  comboAtts;

    juce::ToggleButton btnAiListen, btnBypass, btnAutoGain, btnSidechain, btnAutoSnap, btnKeyLock, btnGateAuto, btnResoOn, btnAirOn, btnPcOn, btnChOn, btnDlOn, btnDlPing, btnRvOn;
    juce::Slider sldAiIntensity, sldOutputTrim, sldMix, sldPitchCenter, sldPitchDrift, sldFormant, sldGateThresh, sldGateRed, sldPreGain, sldPreHpf, sldPreDrive;
    juce::Slider sldEq1G, sldEq2G, sldEq3G, sldEq4G, sldResoDepth, sldResoSharp, sldResoSelect, sldResoSpeed, sldFetIn, sldFetAtt, sldFetRel, sldOptoPeak, sldOptoGain;
    juce::Slider sldDeThresh, sldDeFreq, sldAirGain, sldPcCrush, sldPcTone, sldPcSend, sldChRate, sldChDepth, sldChWidth, sldChSend;
    juce::Slider sldDlFb, sldDlTape, sldDlFilter, sldDlDuck, sldDlSend, sldRvDecay, sldRvDamp, sldRvPre, sldRvDuck, sldRvSend;
    juce::ComboBox cmbStyle, cmbOversampling, cmbKeyRoot, cmbKeyScale, cmbPreType, cmbFetRatio, cmbOptoMode, cmbAirBand, cmbPcAtt, cmbChVoices, cmbDlTime, cmbRvPreset;

    float smoothIn = 0.0f, smoothOut = 0.0f, smoothFetGR = 0.0f, smoothOptoGR = 0.0f, dragStartPitch = 0.0f;
    int draggedBlob = -1;
    juce::Rectangle<float> pitchArea { 38.0f, 118.0f, 1204.0f, 185.0f };
    juce::Rectangle<float> eqArea    { 38.0f, 345.0f, 240.0f, 210.0f };

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessorEditor)
};
'''

FILES["Source/PluginEditor.cpp"] = r'''#include "PluginEditor.h"
 VoxAIAudioProcessorEditor::VoxAIAudioProcessorEditor (VoxAIAudioProcessor& p)
    : AudioProcessorEditor (&p), processor (p)
{
    setLookAndFeel (&lnf);
    bgImage = juce::ImageCache::getFromMemory (BinaryData::background_png, BinaryData::background_pngSize);
    auto cyan = juce::Colour (0xff00d4ff), amber = juce::Colour (0xffff9500), red = juce::Colour (0xffff3b30);

    addToggle (btnAiListen, "ai_listen", "AI LISTEN", cyan);
    btnAiListen.onClick = [this] { if (btnAiListen.getToggleState()) processor.startListening(); };
    addKnob (sldAiIntensity, "ai_intensity", cyan);
    addChoice (cmbStyle, "style", { "Pop / Modern", "Urban / Trap", "Podcast / Voice" });
    addKnob (sldOutputTrim, "output_trim", amber);
    addToggle (btnAutoGain, "auto_gain", "AUTO GAIN", cyan);
    addToggle (btnBypass, "bypass", "BYPASS", red);
    addKnob (sldMix, "mix", cyan);
    addToggle (btnSidechain, "sidechain_on", "SIDECHAIN", cyan);
    addChoice (cmbOversampling, "oversampling", { "2x OS", "4x OS" });

    addKnob (sldPitchCenter, "pitch_center", amber);
    addKnob (sldPitchDrift, "pitch_drift", amber);
    addKnob (sldFormant, "formant", cyan);
    addToggle (btnAutoSnap, "auto_snap", "AUTO-SNAP", cyan);
    addChoice (cmbKeyRoot, "key_root", { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" });
    addChoice (cmbKeyScale, "key_scale", { "Minor", "Major" });
    addToggle (btnKeyLock, "key_lock", "BEAT KEY", cyan);

    addKnob (sldGateThresh, "gate_thresh", cyan);
    addKnob (sldGateRed, "gate_reduction", cyan);
    addToggle (btnGateAuto, "gate_auto", "AI AUTO", cyan);

    addKnob (sldPreGain, "pre_gain", amber);
    addKnob (sldPreHpf, "pre_hpf", amber);
    addChoice (cmbPreType, "pre_type", { "Tube", "Solid State" });
    addKnob (sldPreDrive, "pre_drive", red);

    addKnob (sldEq1G, "eq1_gain", cyan); addKnob (sldEq2G, "eq2_gain", cyan);
    addKnob (sldEq3G, "eq3_gain", cyan); addKnob (sldEq4G, "eq4_gain", cyan);

    addToggle (btnResoOn, "reso_active", "SOOTHE ON", cyan);
    addKnob (sldResoDepth, "reso_depth", cyan); addKnob (sldResoSharp, "reso_sharp", cyan);
int by = 602 ; cmbDlTime.setBounds (572, by + 8, 56, 24);
sldDlFb.setBounds (635, by, 38, 38); sldDlTape.setBounds (678, by, 38, 38); sldDlFilter.setBounds (721, by, 38, 38);
sldDlDuck.setBounds (764, by, 38, 38); sldDlSend.setBounds (810, by, 44, 44);
btnRvOn.setBounds (895, 588, 100, 22); cmbRvPreset.setBounds (1005, 588, 115, 22);
sldRvDecay.setBounds (895, by, 40, 40); sldRvDamp.setBounds (942, by, 40, 40);
sldRvPre.setBounds (989, by, 40, 40); sldRvDuck.setBounds (1036, by, 40, 40); sldRvSend.setBounds (1150, by, 46, 46);
// --- BARRA SUPERIOR (AI LISTEN, INTENSITY, STYLE, OUTPUT) ---
    btnAIListen.setBounds    (45,  55, 195, 48);
    sldAIIntensity.setBounds (375, 44,  68, 68);
    cmbStyle.setBounds       (665, 56, 205, 44);
    sldOutputTrim.setBounds  (1025,44,  68, 68);

    // --- 1. GATE / DE-NOISE ---
    sldGateThresh.setBounds  (560, 292, 46, 46);
    sldGateRed.setBounds     (622, 292, 46, 46);

    // --- 2. RESO-SOOTHE ---
    sldResoDepth.setBounds   (560, 448, 46, 46);
    sldResoSharp.setBounds   (622, 448, 46, 46);

    // --- 3. PREAMP DRIVE ---
    sldPreIn.setBounds       (845, 292, 44, 44);
    sldPreDrive.setBounds    (912, 292, 44, 44);
    sldPreTone.setBounds     (978, 292, 44, 44);

    // --- 4. FET COMP ---
    sldFetIn.setBounds       (555, 372, 42, 42);
    sldFetOut.setBounds      (608, 372, 42, 42);
    sldFetAtt.setBounds      (660, 372, 42, 42);
    sldFetRel.setBounds      (712, 372, 42, 42);

    // --- 5. SMART DE-ESSER & AIR ---
    sldDeEssFreq.setBounds   (845, 448, 44, 44);
    sldDeEssAmt.setBounds    (912, 448, 44, 44);
    sldAirGain.setBounds     (978, 448, 44, 44);

    // --- 6. OPTICAL COMP ---
    sldOptPeak.setBounds     (860, 372, 46, 46);
    sldOptGain.setBounds     (935, 372, 46, 46);

    // --- PARALLEL COMP & STEREO CHORUS ---
    sldParThresh.setBounds   (48,  538, 42, 42);
    sldParRatio.setBounds    (102, 538, 42, 42);
    sldParAtt.setBounds      (156, 538, 42, 42);
    sldParRel.setBounds      (210, 538, 42, 42);
    sldParLevel.setBounds    (268, 532, 52, 52);

    sldChRate.setBounds      (365, 538, 42, 42);
    sldChDepth.setBounds     (418, 538, 42, 42);
    sldChWidth.setBounds     (471, 538, 42, 42);
    sldChMix.setBounds       (524, 538, 42, 42);

    // --- BARRA INFERIOR ---
    sldMix.setBounds         (270, 622, 44, 44);
    btnBypass.setBounds      (38,  632, 95, 26);
    btnAutoGain.setBounds    (415, 632, 105, 26);

    setSize (1360, 720);
    startTimerHz (30);
}

void VoxAIAudioProcessorEditor::mouseDown (const juce::MouseEvent& e)
{
    auto blobs = processor.pitch.getBlobs();
    if (blobs.empty() || ! pitchArea.contains (e.position)) return;
    auto roll = pitchArea.withTrimmedLeft (46.0f).withTrimmedBottom (34.0f);
    double minPpq = blobs.front().start, maxPpq = juce::jmax (minPpq + 4.0, blobs.back().end);
    float rowH = roll.getHeight() / 31.0f;
    for (size_t i = 0; i < blobs.size(); ++i)
    {
        float x1 = juce::jmap ((float) blobs[i].start, (float) minPpq, (float) maxPpq, roll.getX() + 4.0f, roll.getRight() - 4.0f);
        float x2 = juce::jmap ((float) blobs[i].end, (float) minPpq, (float) maxPpq, roll.getX() + 4.0f, roll.getRight() - 4.0f);
        float y = roll.getBottom() - (blobs[i].target - 45.0f + 0.5f) * rowH;
        if (juce::Rectangle<float> (x1, y - rowH * 0.45f, juce::jmax (6.0f, x2 - x1), rowH * 0.9f).contains (e.position))
        { draggedBlob = (int) i; dragStartPitch = blobs[i].target; break; }
    }
}

void VoxAIAudioProcessorEditor::mouseDrag (const juce::MouseEvent& e)
{
    if (draggedBlob >= 0) { processor.pitch.setManualNote (draggedBlob, dragStartPitch - e.getDistanceFromDragStartY() / 6.0f); repaint(); }
}

VoxAIAudioProcessorEditor::~VoxAIAudioProcessorEditor() { setLookAndFeel (nullptr); }

void VoxAIAudioProcessorEditor::addKnob (juce::Slider& s, const juce::String& paramID, juce::Colour accent)
{
    s.setSliderStyle (juce::Slider::RotaryVerticalDrag);
    s.setTextBoxStyle (juce::Slider::TextBoxBelow, false, 44, 13);
    s.setColour (juce::Slider::rotarySliderFillColourId, accent);
    s.setColour (juce::Slider::textBoxTextColourId, juce::Colour (0xffdbe6f5));
    s.setColour (juce::Slider::textBoxOutlineColourId, juce::Colours::transparentBlack);
    addAndMakeVisible (s);
    sliderAtts.push_back (std::make_unique<SliderAtt> (processor.apvts, paramID, s));
}
void VoxAIAudioProcessorEditor::addToggle (juce::ToggleButton& b, const juce::String& paramID, const juce::String& text, juce::Colour accent)
{
    b.setButtonText (text);
    b.setColour (juce::ToggleButton::tickColourId, accent);
    addAndMakeVisible (b);
    buttonAtts.push_back (std::make_unique<ButtonAtt> (processor.apvts, paramID, b));
}

void VoxAIAudioProcessorEditor::addChoice (juce::ComboBox& c, const juce::String& paramID, const juce::StringArray& items)
{
    c.addItemList (items, 1);
    addAndMakeVisible (c);
    comboAtts.push_back (std::make_unique<ComboAtt> (processor.apvts, paramID, c));
}

void VoxAIAudioProcessorEditor::timerCallback()
{
    float targetGr = juce::jmax (0.0f, (float) (*processor.apvts.getRawParameterValue ("opt_peak")) * 0.12f);
    smoothOptGR += (targetGr - smoothOptGR) * 0.25f;
    repaint();
}

void VoxAIAudioProcessorEditor::resized() {}

void VoxAIAudioProcessorEditor::paint (juce::Graphics& g)
{
    if (bgImage.isValid())
        g.drawImage (bgImage, getLocalBounds().toFloat());
    else
        g.fillAll (juce::Colour (0xff0b0f17));

    drawMelodyEditor (g, pitchArea);
    drawSpectralEQ (g, eqArea);
    drawVUMeter (g, { 775.0f, 365.0f, 76.0f, 48.0f }, -smoothOptGR, "GR");
}

void VoxAIAudioProcessorEditor::drawVUMeter (juce::Graphics& g, juce::Rectangle<float> area, float grDb, const juce::String& label)
{
    g.setColour (juce::Colour (0xdd181410));
    g.fillRoundedRectangle (area, 4.0f);
    g.setColour (juce::Colour (0xffffb800).withAlpha (0.5f));
    g.drawRoundedRectangle (area, 4.0f, 1.0f);

    float norm = juce::jlimit (0.0f, 1.0f, 1.0f + grDb / 20.0f);
    float angle = juce::jmap (norm, 0.0f, 1.0f, -0.65f, 0.65f);
    auto pivot = juce::Point<float> (area.getCentreX(), area.getBottom() + 6.0f);
    float len = area.getHeight() * 0.88f;
    auto tip = pivot.translated (std::sin (angle) * len, -std::cos (angle) * len);

    g.setColour (juce::Colour (0xffff3b30));
    g.drawLine (pivot.x, pivot.y, tip.x, tip.y, 2.0f);
    g.setColour (juce::Colour (0xffe8d5b7));
    g.setFont (9.0f);
    g.drawText (label, area.withHeight (14.0f), juce::Justification::centred);
}

void VoxAIAudioProcessorEditor::drawMelodyEditor (juce::Graphics& g, juce::Rectangle<float> area)
{
    g.setColour (juce::Colour (0xaa0d1320));
    g.fillRoundedRectangle (area, 6.0f);
    auto blobs = processor.pitch.getBlobs();
    if (blobs.empty()) return;
    double minPpq = blobs.front().start, maxPpq = juce::jmax (minPpq + 4.0, blobs.back().end);
    float rowH = area.getHeight() / 36.0f;
    for (size_t i = 0; i < blobs.size(); ++i)
    {
        float x1 = juce::jmap ((float) blobs[i].start, (float) minPpq, (float) maxPpq, area.getX() + 4.0f, area.getRight() - 4.0f);
        float x2 = juce::jmap ((float) blobs[i].end, (float) minPpq, (float) maxPpq, area.getX() + 4.0f, area.getRight() - 4.0f);
        float y = area.getBottom() - (blobs[i].target - 45.0f + 0.5f) * rowH;
        g.setColour ((int) i == draggedBlob ? juce::Colour (0xffffb800) : juce::Colour (0xff00d4ff));
        g.fillRoundedRectangle (x1, y - rowH * 0.45f, juce::jmax (6.0f, x2 - x1), rowH * 0.9f, 3.0f);
    }
}

void VoxAIAudioProcessorEditor::drawSpectralEQ (juce::Graphics& g, juce::Rectangle<float> area)
{
    g.setColour (juce::Colour (0xaa0d1320));
    g.fillRoundedRectangle (area, 6.0f);
    juce::Path p;
    float timePhase = (float) juce::Time::getMillisecondCounterHiRes() * 0.004f;
    for (int i = 0; i < 64; ++i)
    {
        float x = juce::jmap ((float) i, 0.0f, 63.0f, area.getX() + 4.0f, area.getRight() - 4.0f);
        float wave = std::sin (i * 0.25f + timePhase) * 8.0f + std::cos (i * 0.12f - timePhase * 0.7f) * 6.0f;
        float y = area.getCentreY() + wave;
        if (i == 0) p.startNewSubPath (x, y); else p.lineTo (x, y);
    }
    g.setColour (juce::Colour (0xff00d4ff));
    g.strokePath (p, juce::PathStrokeType (1.5f));
}
'''


FILES["Source/CustomLookAndFeel.h"]= r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "BinaryData.h"

class VoxLookAndFeel : public juce::LookAndFeel_V4
{
public:
    VoxLookAndFeel()
    {
        auto rawKnob = juce::ImageCache::getFromMemory (BinaryData::knob_png, BinaryData::knob_pngSize);
        if (rawKnob.isValid())
        {
            knobImg = juce::Image (juce::Image::ARGB, rawKnob.getWidth(), rawKnob.getHeight(), true);
            juce::Graphics g (knobImg);
            juce::Path circle;
            float pad = rawKnob.getWidth() * 0.08f;
            circle.addEllipse (pad, pad, rawKnob.getWidth() - pad * 2.0f, rawKnob.getHeight() - pad * 2.0f);
            g.reduceClipRegion (circle);
            g.drawImageAt (rawKnob, 0, 0);
        }
        setColour (juce::ComboBox::backgroundColourId, juce::Colour (0xff12151a));
        setColour (juce::ComboBox::textColourId, juce::Colour (0xff00d4ff));
        setColour (juce::ComboBox::outlineColourId, juce::Colour (0xff2e3642));
        setColour (juce::PopupMenu::backgroundColourId, juce::Colour (0xff181c22));
        setColour (juce::PopupMenu::textColourId, juce::Colours::white);
        setColour (juce::PopupMenu::highlightedBackgroundColourId, juce::Colour (0xff0088aa));
    }

    void drawRotarySlider (juce::Graphics& g, int x, int y, int width, int height,
                           float sliderPos, const float rotaryStartAngle,
                           const float rotaryEndAngle, juce::Slider& slider) override
    {
        auto bounds = juce::Rectangle<float> ((float) x, (float) y, (float) width, (float) height).reduced (2.0f);
        auto radius = juce::jmin (bounds.getWidth(), bounds.getHeight()) / 2.0f;
        auto centre = bounds.getCentre();
        auto angle = rotaryStartAngle + sliderPos * (rotaryEndAngle - rotaryStartAngle);
        auto accent = slider.findColour (juce::Slider::rotarySliderFillColourId);
        if (accent.isTransparent()) accent = juce::Colour (0xff00d4ff);

        juce::Path bgArc, valArc;
        float arcR = radius + 2.5f;
        bgArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, rotaryEndAngle, true);
        valArc.addCentredArc (centre.x, centre.y, arcR, arcR, 0.0f, rotaryStartAngle, angle, true);
        g.setColour (juce::Colour (0x55000000));
        g.strokePath (bgArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));
        g.setColour (accent);
        g.strokePath (valArc, juce::PathStrokeType (2.2f, juce::PathStrokeType::curved, juce::PathStrokeType::rounded));

        g.setColour (juce::Colour (0xaa000000));
        g.fillEllipse (centre.x - radius + 2.0f, centre.y - radius + 4.0f, radius * 2.0f, radius * 2.0f);

        if (knobImg.isValid())
        {
            float scale = (radius * 2.15f) / (float) knobImg.getWidth();
            auto transform = juce::AffineTransform::translation (-knobImg.getWidth() * 0.5f, -knobImg.getHeight() * 0.5f)
                                 .scaled (scale).rotated (angle).translated (centre.x, centre.y);
            g.drawImageTransformed (knobImg, transform, false);
        }
        else
        {
            juce::ColourGradient grad (juce::Colour (0xff555b65), centre.x - radius * 0.4f, centre.y - radius * 0.4f,
                                       juce::Colour (0xff1a1d22), centre.x + radius, centre.y + radius, true);
            g.setGradientFill (grad);
            g.fillEllipse (centre.x - radius, centre.y - radius, radius * 2.0f, radius * 2.0f);
        }

        juce::Path pointer;
        pointer.addRoundedRectangle (-1.5f, -radius * 0.82f, 3.0f, radius * 0.38f, 1.5f);
        g.setColour (accent.brighter (0.4f));
        g.fillPath (pointer, juce::AffineTransform::rotation (angle).translated (centre.x, centre.y));
    }
void drawToggleButton (juce::Graphics& g, juce::ToggleButton& b, bool hover, bool) override
    {
        auto r = b.getLocalBounds().toFloat().reduced (1.0f);
        bool on = b.getToggleState();
        auto col = b.findColour (juce::ToggleButton::tickColourId);
        if (col.isTransparent()) col = juce::Colour (0xff00d4ff);

        g.setColour (on ? col.withAlpha (0.28f) : juce::Colour (0xff15181e));
        g.fillRoundedRectangle (r, 4.0f);
        g.setColour (on ? col : juce::Colour (0xff38404c).brighter (hover ? 0.2f : 0.0f));
        g.drawRoundedRectangle (r, 4.0f, 1.3f);
        g.setColour (on ? juce::Colours::white : juce::Colour (0xff9aa4b2));
        g.setFont (juce::FontOptions (11.0f, juce::Font::bold));
        g.drawFittedText (b.getButtonText(), b.getLocalBounds(), juce::Justification::centred, 1);
    }

private:
    juce::Image knobImg;
};
'''

FILES["Source/PluginEditor.h"] = r'''#pragma once
#include <juce_gui_basics/juce_gui_basics.h>
#include "PluginProcessor.h"
#include "CustomLookAndFeel.h"

class VoxAIAudioProcessorEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit VoxAIAudioProcessorEditor (VoxAIAudioProcessor&);
    ~VoxAIAudioProcessorEditor() override;
    void paint (juce::Graphics&) override;
    void resized() override;
    void mouseDown (const juce::MouseEvent&) override;
    void mouseDrag (const juce::MouseEvent&) override;

private:
    void timerCallback() override;
    void addKnob (juce::Slider& s, const juce::String& paramID, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addToggle (juce::ToggleButton& b, const juce::String& paramID, const juce::String& text, juce::Colour accent = juce::Colour (0xff00d4ff));
    void addChoice (juce::ComboBox& c, const juce::String& paramID, const juce::StringArray& items);
    void drawVUMeter (juce::Graphics& g, juce::Rectangle<float> area, float grDb, const juce::String& label);
    void drawMelodyneEditor (juce::Graphics& g, juce::Rectangle<float> area);
    void drawSpectralEQ (juce::Graphics& g, juce::Rectangle<float> area);

    VoxAIAudioProcessor& processor;
    VoxLookAndFeel lnf;
    juce::Image bgImage;

    using SliderAtt = juce::AudioProcessorValueTreeState::SliderAttachment;
    using ButtonAtt = juce::AudioProcessorValueTreeState::ButtonAttachment;
    using ComboAtt  = juce::AudioProcessorValueTreeState::ComboBoxAttachment;
    std::vector<std::unique_ptr<SliderAtt>> sliderAtts;
    std::vector<std::unique_ptr<ButtonAtt>> buttonAtts;
    std::vector<std::unique_ptr<ComboAtt>>  comboAtts;

    juce::ToggleButton btnAiListen, btnBypass, btnAutoGain, btnSidechain, btnAutoSnap, btnKeyLock, btnGateAuto, btnResoOn, btnAirOn, btnPcOn, btnChOn, btnDlOn, btnDlPing, btnRvOn;
    juce::Slider sldAiIntensity, sldOutputTrim, sldMix, sldPitchCenter, sldPitchDrift, sldFormant, sldGateThresh, sldGateRed, sldPreGain, sldPreHpf, sldPreDrive;
    juce::Slider sldEq1G, sldEq2G, sldEq3G, sldEq4G, sldResoDepth, sldResoSharp, sldResoSelect, sldResoSpeed, sldFetIn, sldFetAtt, sldFetRel, sldOptoPeak, sldOptoGain;
    juce::Slider sldDeThresh, sldDeFreq, sldAirGain, sldPcCrush, sldPcTone, sldPcSend, sldChRate, sldChDepth, sldChWidth, sldChSend;
    juce::Slider sldDlFb, sldDlTape, sldDlFilter, sldDlDuck, sldDlSend, sldRvDecay, sldRvDamp, sldRvPre, sldRvDuck, sldRvSend;
    juce::ComboBox cmbStyle, cmbOversampling, cmbKeyRoot, cmbKeyScale, cmbPreType, cmbFetRatio, cmbOptoMode, cmbAirBand, cmbPcAtt, cmbChVoices, cmbDlTime, cmbRvPreset;

    float smoothIn = 0.0f, smoothOut = 0.0f, smoothFetGR = 0.0f, smoothOptoGR = 0.0f, dragStartPitch = 0.0f;
    int draggedBlob = -1;
    juce::Rectangle<float> pitchArea { 38.0f, 118.0f, 1204.0f, 185.0f };
    juce::Rectangle<float> eqArea    { 38.0f, 345.0f, 240.0f, 210.0f };

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (VoxAIAudioProcessorEditor)
};
'''


def placeholder_png(path, w, h, rgb):
    if os.path.exists(path):
        return
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    raw = (b"\x00" + bytes(rgb) * w) * h
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9))
                + chunk(b"IEND", b""))


def main():
    for path, text in FILES.items():
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("OK", path)
    os.makedirs("Resources", exist_ok=True)
    placeholder_png("Resources/background.png", 1280, 720, (24, 27, 30))
    placeholder_png("Resources/knob.png", 128, 128, (120, 124, 128))


if __name__ == "__main__":
    main()
