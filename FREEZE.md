# FREEZE — Dark Factory Blueprint V1.2.2

Dibekukan pada 6 Desember 2026, setelah re-audit V1.2.1: Neon XHigh **GO**; Carbon High **mandat GO**, dan kelima bug `ref/` yang dilaporkannya ditutup di V1.2.2.

Aturan: file di bawah **tidak diubah** selama Tahap 2. Perubahan pada mandat atau kontrak berarti membuka putaran audit baru, dan hanya dipicu bila VERIFY LOCALLY #1 gagal.
Kode `ref/` dipromosikan ke repo kerja apa adanya. Perbaikan berikutnya wajib disertai tes baru, dan 99 tes yang ada harus tetap lulus.

Cek: `sha256sum -c` dengan baris-baris di blok bawah (jalankan dari root paket).

```
6ef5a75759b6658b58e716d7364c6b749dc9e2c704e368d17dd47c32e306525a  mandates/lead-architect.md
809c9f8437ad77e47b6fb2d1d150c5311d6c22218529645eceb60f278f2ff0f8  mandates/core-builder.md
43b7c7a43a2228490cfb9d21404c9b36081a4b163470659ec9cecbc2b8adaa2c  mandates/gate-verifier.md
6a30cc7150723f6effd1d4aa7c96cddd123f60be0d5c86226c345b8beb7e43fb  STAGE2-INFRASTRUCTURE-CONTRACT.md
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
```
