# PELITA · Prognosa SFC & NPHR

Aplikasi web untuk prognosa bulanan **SFC dan NPHR** PLTU batubara. Inputnya beban gross (rata-rata atau jam per pita beban) dan nilai kalor batubara. Perhitungannya memakai model siklus uap **IDAES** yang dikalibrasi dari data Performance Test.

Bagian dari PELITA (Performance & Efficiency Live Insight for Thermal Assets). Aplikasi ini berdiri sendiri dan tidak terhubung ke PI.

## Fitur
- Input per unit per bulan: hari operasi, beban gross rata-rata **atau** jam per pita beban, GCV, harga batubara, target RKAP, koreksi realisasi.
- Loader **template Excel**: unduh, isi, lalu unggah.
- Peta performa (grid beban × GCV) dihitung model IDAES sekali per unit. Prognosa bulanan memakai interpolasi, jadi cepat.
- Hasil: NPHR, GPHR, SFC gross/netto, produksi MWh, kebutuhan batubara (ton), biaya. Tersedia per bulan, per unit dan per pembangkit, dengan grafik vs target dan export Excel.
- Pengaturan per unit di aplikasi: file PT, DMN, batas coal, pemakaian sendiri (aux), kurva sliding pressure, parameter operasi asumsi.
- Login username + kata sandi (opsional, lewat Secrets).

## Deploy di Streamlit Community Cloud
1. Buat repo GitHub baru dan upload seluruh isi folder ini, termasuk `.streamlit/` dan `.gitignore`.
2. Buka https://share.streamlit.io → **Create app**, lalu pilih repo:
   - Main file path: `app_prognosa.py`
   - Advanced settings → Python **3.12**
   - Secrets (akun login, satu baris per pengguna):
     ```
     [users]
     admin = "kata-sandi-kuat"
     engineer = "kata-sandi-lain"
     ```
     Tanpa Secrets, aplikasi terbuka tanpa login.
3. Klik **Deploy**. Instalasi pertama ± 5–10 menit. Saat pertama dibuka, solver IPOPT dan pustaka IAPWS-95 diunduh otomatis (± 1–3 menit).
4. Bagikan link aplikasi ke pengguna. Akun bisa ditambah di Settings → Secrets kapan saja.

## Menjalankan di PC / server sendiri
```
conda activate idaes
streamlit run app_prognosa.py --server.port 8503
```

## Memakai untuk unit / PLTU lain
- Taruh file PT unit di `data/` dan sesuaikan `units_config.py` (nama file, DMN, batas coal), atau unggah file PT langsung di aplikasi.
- DMN, batas coal, koefisien aux, kurva sliding pressure dan parameter operasi bisa diubah di panel ① aplikasi.
- Model mengasumsikan susunan siklus subkritis 1 reheat, 3 HPH + deaerator + 4 LPH, dan BFP digerakkan turbin. Template PT harus sama dengan template PT PELITA.

## Catatan
- NPHR model = kondisi steady. Gunakan **koreksi realisasi (%)** untuk start-stop, transien dan degradasi. Kalibrasi dari selisih realisasi vs model bulan-bulan sebelumnya.
- Di luar rentang peta performa, nilai dipotong ke tepi grid. Peringatan muncul bila coal flow melebihi batas mill.
- Banyak pengguna bisa memakai bersamaan. Perhitungan model diantrekan, dan hasil yang sama diambil dari cache.

## Isi folder
| File | Fungsi |
|---|---|
| `app_prognosa.py` | aplikasi Streamlit (file utama) |
| `simulasi_pltu_idaes.py`, `rekonsiliasi_pt_idaes.py`, `boiler_model.py` | model siklus IDAES, kalibrasi PT, efisiensi boiler |
| `units_config.py` | daftar unit: file PT, DMN, batas coal |
| `data/` | file PT referensi |
| `requirements.txt`, `packages.txt` | paket untuk Streamlit Cloud |
| `.streamlit/config.toml`, `.streamlit/secrets.toml.example` | pengaturan & contoh akun login |
