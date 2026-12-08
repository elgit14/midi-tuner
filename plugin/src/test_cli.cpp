// prueba fuera de tiempo real: audio mono float32 + eventos MIDI -> audio afinado
#include "TunerEngine.hpp"
#include <cstdio>
#include <cstdlib>
#include <chrono>
int main(int argc, char** argv) {
    if (argc < 5) { std::fprintf(stderr, "uso: in.raw sr eventos.txt out.raw [fuerza suavidad vibrato hold autooct]\n"); return 1; }
    double sr = std::atof(argv[2]);
    FILE* f = std::fopen(argv[1], "rb");
    std::vector<float> x; float v; while (std::fread(&v, 4, 1, f) == 1) x.push_back(v); std::fclose(f);
    struct E { double t; int st, d1, d2; }; std::vector<E> evs;
    FILE* fe = std::fopen(argv[3], "r"); E e; while (std::fscanf(fe, "%lf %d %d %d", &e.t, &e.st, &e.d1, &e.d2) == 4) evs.push_back(e); std::fclose(fe);
    auto* t = new mt::Tuner();
    if (argc > 5) t->p.strength = std::atof(argv[5]);
    if (argc > 6) t->p.retuneMs = std::atof(argv[6]);
    if (argc > 7) t->p.vibrato = std::atof(argv[7]);
    if (argc > 8) t->p.hold = std::atoi(argv[8]);
    if (argc > 9) t->p.autoOctave = std::atoi(argv[9]);
    t->prepare(sr);
    const int L = t->latency(), B = 512;
    std::fprintf(stderr, "latencia %d muestras (%.1f ms)\n", L, 1000.0 * L / sr);
    size_t total = x.size() + L; x.resize(total + B, 0.f);
    std::vector<float> y(total + B, 0.f);
    size_t ei = 0;
    auto t0 = std::chrono::steady_clock::now();
    for (size_t pos = 0; pos < total; pos += B) {
        while (ei < evs.size() && (size_t)(evs[ei].t * sr) < pos + B) {
            int fr = (int)((long)(evs[ei].t * sr) - (long)pos); if (fr < 0) fr = 0;
            t->addMidi(fr, evs[ei].st, evs[ei].d1, evs[ei].d2); ++ei;
        }
        const float* in[1] = { x.data() + pos }; float* out[1] = { y.data() + pos };
        t->process(in, out, 1, B);
    }
    double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    std::fprintf(stderr, "proceso %.2f s para %.2f s de audio (%.1f%% de CPU de un nucleo)\n", secs, x.size() / sr, 100 * secs / (x.size() / sr));
    FILE* fo = std::fopen(argv[4], "wb"); std::fwrite(y.data() + L, 4, total - L, fo); std::fclose(fo);
}
