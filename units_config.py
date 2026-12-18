"""
Konfigurasi unit untuk PELITA Prognosa.
REF_PT  : nama file PT referensi (taruh di folder data/, atau unggah lewat aplikasi)
NET_MAX : daya mampu netto (MW) · COAL_MAX : batas coal flow total / kapasitas mill (t/h)
Nilai DMN, batas coal, pemakaian sendiri dan kurva sliding pressure bisa diubah juga di aplikasi.
"""
PLANT_NAME = "PLTU Pelabuhan Ratu · 3 × 350 MW"

UNITS = {
    1: dict(REF_PT="Unit 1 Performance Test Juli 2026.xlsm", NET_MAX=323.0, COAL_MAX=225.0),
    2: dict(REF_PT="Unit 2 Performance Test Agustus 2025.xlsm", NET_MAX=323.0, COAL_MAX=225.0),
    3: dict(REF_PT="Unit 3 Performance Test September 2026.xlsm", NET_MAX=323.0, COAL_MAX=225.0,
            KAL_LP=False, ETA_LP=0.715),   # neraca batubara PT Sep 2026 tidak konsisten -> LP dikunci
}
