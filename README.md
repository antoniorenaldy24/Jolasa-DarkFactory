# Dark Factory Blueprint — V1.2.2 (final, frozen)

V1.2.2 adalah paket final, dibuat setelah re-audit V1.2.1:
- **Neon XHigh:** GO.
- **Carbon High:** mandat GO.

Isinya patch bootstrap Tahap 2 yang diminta kedua auditor: bug lokal `ref/` ditutup, ditambah 26 tes regresi dan simulator yang menjalankan kode `ref/` asli. **Mandat tidak berubah dari V1.2.1 dan dibekukan** (`FREEZE.md`). Langkah berikutnya implementasi Tahap 2.

## Isi

| Path | Isi |
|---|---|
| `V1.2.2-DISPOSITION.md` | Konvergensi, reproduksi klaim, disposition matrix 13 butir, hasil, serah terima Tahap 2 |
| `FREEZE.md` | Daftar file beku + SHA-256 (mandat, kontrak, `ref/`) |
| `STAGE2-INFRASTRUCTURE-CONTRACT.md` | Kontrak normatif Tahap 2 (English): 44 acceptance test, 9 VERIFY LOCALLY |
| `mandates/` | 3 mandat final: ≈1.050 / 1.231 / 1.160 token |
| `ref/` | Conformance kit yang menjadi fondasi Tahap 2: `dfref` (gitops, hookcheck, guards, route, inbox, outbox, procs, atomic), `.githooks`, `bin/run`. **99 tes** |
| `sim/` | `protocol_sim_v12.py` (model protokol, 15 skenario × 1.000 run) dan `ref_coupled_sim.py` (model yang sama melalui `dfref.outbox` asli) beserta hasilnya |
| `repro/` | Probe yang mereproduksi klaim re-audit V1.1, V1.2 dan V1.2.1 terhadap kode lama di `history/` |
| `tools/` | `lint12.py` + penghitung token |
| `history/` | V1.1, V1.2, V1.2.1 (dokumen, mandat, ref, sim) untuk jejak audit |

## Menjalankan bukti (Linux/WSL2, Python 3.10+, git)

```bash
python3 -m pytest -q ref/tests                              # 99 passed
python3 tools/lint12.py mandates/                           # PASS x3
python3 sim/protocol_sim_v12.py 1000                        # 0 DEADLOCK/CORRUPT/LIVELOCK/terminal ganda
python3 sim/ref_coupled_sim.py 300                          # dfref asli: 0 re-inject melewati cap, 0 baton hilang
python3 repro/v1.2.1/probe_v121.py history/v1.2.1           # klaim re-audit V1.2.1 pada kode lama
sed -n '/^```$/,/^```$/p' FREEZE.md | grep -v '```' | sha256sum -c   # integritas freeze
```

## Tahap 2: urutan kerja

1. VERIFY LOCALLY #1–#3 (kontrak §14): hook adapter + posting sebagai seat; `turn_timeout_s` dan timeout bash OpenCode; Docker air-gap + sidecar + Chromium di WSL2.
2. Promosikan `ref/` → `bin/lib/dfref`, `.githooks/`, `bin/run`.
3. Bangun `bin/turn`, lalu `verification/gate.sh` + `df-faultproxy` + `df-execd`, lalu `bin/preflight` + `bin/vendor-fetch`.
4. Jalankan acceptance test T1–T44, lalu dry run 2 stage dengan model 9B (T17).
