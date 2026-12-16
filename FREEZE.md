# FREEZE — Dark Factory Blueprint V1.2.2 (diperbarui ADR-008, ADR-009, ADR-010 & ADR-011, V1.3.7)

Dibekukan pada 6 Desember 2026, setelah re-audit V1.2.1: Neon XHigh **GO**; Carbon High **mandat GO**, dan kelima bug `ref/` yang dilaporkannya ditutup di V1.2.2.

Aturan: file di bawah **tidak diubah** selama Tahap 2. Perubahan pada mandat atau kontrak berarti membuka putaran audit baru, dan hanya dipicu bila VERIFY LOCALLY #1 gagal.
Kode `ref/` dipromosikan ke repo kerja apa adanya. Perbaikan berikutnya wajib disertai tes baru, dan 99 tes yang ada harus tetap lulus.

## Pembukaan ulang ADR-008 (11 Desember 2026)

Audit V1.3.3 (`02-claude-audit.md`) menemukan bahwa mandat beku gagal di gerbang diskualifikasi resmi `harness check`:
- gate 1: keempat mandat tidak punya baris `Harness:` dan `Model:` (8 temuan di setiap track);
- gate 4 (track TLV `dispatch`): notasi `stage-<n>/ledger.md` dibaca sebagai endpoint `/ledger`, yang ada di vocabulary track itu (4 temuan).

Karena itu FREEZE dibuka **satu kali** lewat [ADR-008](ADR-008-PARADIGM-S.md):
- hash ketiga mandat lama diganti dengan teks V1.3.4 (header 3 baris, notasi `stage-N/`, aturan background `$TMPDIR`, ledger NEW/CHANGED/REMOVED/BASELINE, isolasi verifier, build network);
- `mandates/craft-reviewer.md` masuk sebagai entri ke-24, karena seat keempat juga dinilai gate 1 dan gate 4;
- `STAGE2-INFRASTRUCTURE-CONTRACT.md` dan seluruh `ref/**` **tidak berubah** (19 + 1 hash tetap). Penyimpangan kode dari kontrak dicatat di ADR-008 §6.

Bukti: `tools/lint12.py` PASS ×4, `tools/mandate_vocab.py` 0 temuan, dan `harness check` resmi 0 temuan gate 1 / gate 4 untuk mandat di kelima track (SF toy/dossier, TLV dispatch/toy, WD tablekeeper). Aturan di atas tetap berlaku untuk 24 file ini.

## Pembaruan header profil ADR-009 (11 Desember 2026)

Setelah pengumuman resmi Starfield Labs (10 Des 2026) menghapus kategori small-model `<= 32B`, [ADR-009](ADR-009-MULTI-MODEL-PROFILES.md) memisahkan konfigurasi model ke profil multi-model (`c17a-ow` aktif default; `c17b-hybrid`, `c15-apex` tersedia). Hanya baris 2-3 (`Model:` / `Effort:`) keempat mandat yang diperbarui lewat `tools/profile_switch.py c17a-ow` — isi aturan mandat, `STAGE2-INFRASTRUCTURE-CONTRACT.md`, dan seluruh `ref/**` tidak berubah (`24/24` SHA-256 tetap utuh).

Pada Batch 2 (`A6`), `mandates/craft-reviewer.md` diperbarui menjadi Release Reviewer (menjalankan `bin/run rel -- bin/release-check <N>`, memblokir `CRAFT_APPROVED` saat `OVERSHOOT` / gagal suite resmi, dan inspeksi VLM mendalam pada `ui-preview*` JPEG); 23 file lainnya tetap identik (`24/24` SHA-256 utuh).

## Pembukaan ulang ADR-010 (14 Desember 2026)

Pada V1.3.6 Batch 3 (`T11'b`), FREEZE dibuka **satu kali** lewat [ADR-010](ADR-010-V136-CHAMPIONSHIP.md) untuk menyelaraskan keempat mandat (`V1.3.6`: header SLA/UI, `EVALUATOR:`, `FINAL_REPORT`, listen backlog ≥128, larangan docker langsung builder, `@pytest.mark.sla`/`previous_base_url`/`bin/test-preflight`, `bin/score-lab`, `RECHECK`, serta klausul `UNAVAILABLE` tanpa paket kickoff) dan `STAGE2-INFRASTRUCTURE-CONTRACT.md` (kontrak `SEATCTX`/`seat-launch`, `DF_HOOK=1` hanya di luar konteks seat, ringkasan `K10`/`K12`/`K11a`/`FINAL_REPORT`).

- Tepat **5** baris hash berubah (4 mandat + `STAGE2-INFRASTRUCTURE-CONTRACT.md`).
- Seluruh **19** baris `ref/**` tetap byte-identik dengan `8d5f3d0` (`tests/fixtures/b3/freeze_8d5f3d0.txt`), dan 99 tes `ref/tests` tetap hijau tanpa perubahan.
- Baris 1–3 header profil aktif (`c17a-ow`) pada keempat mandat tidak diubah.
- **Addendum 22-A (B3.1, 15 Desember 2026):** hanya hash `mandates/lead-architect.md` yang diperbarui (menyelaraskan nilai `none` untuk `REQUEST_LIMIT:`/`CONCURRENCY_LIMIT:` dan syarat `SLA_PROBE_PATHS:` dengan `plan.parse_ledger`, NB-3); 23 hash lainnya (19 `ref/**`, 3 mandat lain, dan `STAGE2-INFRASTRUCTURE-CONTRACT.md`) tetap identik dengan `9fb3b3e`.

## Pembukaan ulang ADR-011 (15 Desember 2026)

Pada V1.3.7 Batch 5 (`T21`), FREEZE dibuka **satu kali** lewat [ADR-011](ADR-011-V137-CHAMPIONSHIP.md) untuk menyelaraskan keempat mandat (`V1.3.7`: batas REQ mengikuti TASK, `MATERIALS:`, `SCORE_OBJECTIVE:`/`BASELINE_ENV:`, `stage-N/bench/run.py` + `bin/bench` + keluar `WO-SCORE` via `BLOCKED`/`NO_PROGRESS`, rujukan stage spec pada handoff, `@pytest.mark.sla` terautentikasi, `capture_ui_state(page, name)`, `FAILURE_SUMMARIES`, `ui-state-*`, dan audit `negative-space`) serta menambahkan Seksi 16 (append-only) pada `STAGE2-INFRASTRUCTURE-CONTRACT.md`.

- Tepat **5** baris hash berubah (4 mandat + `STAGE2-INFRASTRUCTURE-CONTRACT.md`).
- Seluruh **19** baris `ref/**` tetap byte-identik dengan `8d5f3d0` (`tests/fixtures/b3/freeze_8d5f3d0.txt`), dan 99 tes `ref/tests` tetap hijau tanpa perubahan.
- Baris 1–3 header profil aktif (`c17a-ow`) pada keempat mandat tidak diubah.

Cek: `sha256sum -c` dengan baris-baris di blok bawah (jalankan dari root paket).

```
44f8632a5a914c64faccf78246288ef9d61d9ccbfc7774a7cffc84ae2830097c  mandates/lead-architect.md
58f07eae7d3a071562bb5a5e4ccfa0bbada930a083947aafe5ff689d1d7a0314  mandates/core-builder.md
b8b51db9fbac043a4629e3a497b43004ae80b881cd439777e284cf01ce9016c9  mandates/gate-verifier.md
3e0db2bcba6751c42cf33687bb26769565f9f90247edae05ddbb543ffeed6688  STAGE2-INFRASTRUCTURE-CONTRACT.md
7e2c551dc047aa3adfdcde2c4cffd55be0feb7f31dbdc828c33cad0fd07a0a0b  ref/bin/run
f674addc21c7b8cb2e6643373a3183e3eca481e7a0db41921c8cdc351f7133d4  ref/hooks/commit-msg
c0c3d3d260ac0f784080116e13d35060b7993b6a1459f838282251bc1e0e8266  ref/hooks/pre-commit
10ca34dc9c31252acf499e26d7c18a5752c62a3fe0740d51f3156bc6d6d5b4e9  ref/lib/dfref/__init__.py
c0aee814c0332d22fc76452b3eae43d719858327e7831827ffce94fd7d42d115  ref/lib/dfref/atomic.py
210762627b8cfa3f79565adedb78d68443b525491aa3c9ba33e97ce32a85b12d  ref/lib/dfref/gitops.py
8fb34aff789ac2cfe34cc7abd75805714618d72cf24678f8e5d338adbb155a35  ref/lib/dfref/guards.py
0616bfbd1073350d32303866078ec747991e76d981c4f71566d4e57fcc2c646c  ref/lib/dfref/hookcheck.py
ca03586c0dbdb62645d79775a0059d64c88011af50ed63544bd89d6f5d0938f5  ref/lib/dfref/inbox.py
f84327f042b23fa14396048d03ef2802d7b5334a2d489bc6f2a99e628c926210  ref/lib/dfref/outbox.py
7c2ea69570f5d2f88da66d3def46e834ada3be0d439c40fea7897b3e8c020222  ref/lib/dfref/paths.py
1f18f65bd7981502c68e6bd9a6a69bf256d6ef603bbb1c085e470c88d0c2c130  ref/lib/dfref/procs.py
892b85efcd879c81c33c46f9146dfe6d9663fba04f36cf1e561b5865dfd65ae1  ref/lib/dfref/route.py
72785b6fcf7139efd09eb2df6c9c3251caddd47935442403a02af8879ea98161  ref/tests/conftest.py
72cfdeb5ee609a1453f53c87cc2aa34375e6f4f7e447900b17286f418ec50225  ref/tests/test_git_seams.py
e46a9c5342f9ba7438a75d20c11d40cfb3f1aaced95246a71fe2eaeec4295576  ref/tests/test_guards_route.py
d9d6a4f8d79b49b7982bbb565ef9c874a613eb3f3880343fe2e08a605b290601  ref/tests/test_run_inbox.py
23a69daaf5051243f28a00424905cc4b97470d1a161d209542662d7f368d9690  ref/tests/test_v121_regressions.py
2b828ad91b232c598efc9c0af7997540f73dd9cc5337f3a06fa9e4523948ce6a  ref/tests/test_v122_regressions.py
4fd083b688e2ebb4486aaf91fec5302ee1f93b054859d443fd8b8afa068e18b1  mandates/craft-reviewer.md
```
