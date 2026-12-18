"""
Tahap 1 - Rekonsiliasi heat balance PLTU Pelabuhan Ratu Unit 1 dari data Performance Test
Properti air/uap: IDAES IAPWS-95

Ide dasar
---------
Flow main steam / feedwater dari DCS tidak konsisten antar sheet, jadi flow TIDAK diambil
dari Excel. Flow feedwater (Mf) dicari sehingga daya poros turbin hasil hitungan sama dengan
daya generator terukur (pengukuran paling akurat). Semua flow lain (ekstraksi, kondensat,
BFPT, reheat) diturunkan dari neraca massa & energi tiap heater.

Hasil per test:
  - flow hasil rekonsiliasi vs flow DCS / sheet
  - efisiensi HP, IP, LP per section
  - turbine cycle heat rate & cek efisiensi boiler I/O vs heat loss

Cara pakai
----------
  conda activate idaes
  pip install openpyxl
  python rekonsiliasi_pt_idaes.py  "C:\\folder\\berisi\\file_PT"

Semua file "*Performance_Test*.xlsm" di folder itu akan diproses.
Hasil tersimpan di hasil_rekonsiliasi.csv (folder yang sama).
"""

import sys
import os
import glob
import csv
import math
import warnings

# ----------------------------------------------------------------------------
# PARAMETER ASUMSI (silakan disesuaikan)
# ----------------------------------------------------------------------------
CFG = dict(
    PATM_KPA=101.325,      # tekanan atmosfer lokal (kPa) - ganti dengan barometer saat test
    ETA_GEN=0.987,         # efisiensi generator
    ETA_MECH=0.995,        # efisiensi mekanis turbin (bearing, dll)
    LEAK_HP_TPH=1.0,       # kebocoran steam chest / gland HP (t/h), dari HBD ~0.93-1.07
    EXH_LOSS_KJKG=25.0,    # exhaust loss LP (ELEP -> UEEP), kJ/kg; knob kalibrasi
    BAUMANN=1.0,           # faktor Baumann: penurunan efisiensi per 1% kebasahan
    LP_WET_BASE="LP2",     # efisiensi dasar section basah: "LP2" atau "AVG" (rata LP1 & LP2)
    LP_ETA_OVERRIDE=None,  # mis. 0.88 -> abaikan efisiensi LP terukur (uji sensitivitas)
    ETA_BFP=0.80,          # efisiensi pompa BFP (hidrolik)
    ETA_BFPT=0.80,         # efisiensi isentropik turbin BFPT
    ETA_BFPT_MECH=0.98,
    V_FW=0.00112,          # volume spesifik air umpan (m3/kg)
    DRAIN_DP=0.97,         # tekanan shell heater = 97% tekanan ekstraksi
    LEAK_UNACC_TPH=0.0,    # kebocoran tak terukur (level DA + hotwell), metode komisioning
)

# Baseline PT komisioning (laporan turbine performance test, 2014)
# (daya generator Pm MW, THR test kJ/kWh, THR terkoreksi kJ/kWh, main steam t/h)
BASELINE_KOMISIONING = [
    (180.145, 8415.4, 8346.6, 534.25),
    (270.208, 8071.1, 7996.9, 815.33),
    (351.461, 7974.6, 7871.4, 1088.75),
]


# Koefisien koreksi THR (% per satuan) diturunkan dari nilai koreksi di laporan
# komisioning (Rc / deviasi kondisi) pada 3 titik beban. Kolom:
# (MW, MS_T %/C, RH_T %/C, RH_dP %/%-pt, RH_spray %/(t/h), SH_spray %/(t/h),
#  backP %/kPa, MS_P %/MPa, P_MS_desain MPa(a), T_FW komisioning C)
KOEF_KOREKSI = [
    (180.145, 0.03900, 0.02966, 0.09228, 0.02435, 0.005989, 1.351, -0.2536, 11.439, 241.89),
    (270.208, 0.03481, 0.02640, 0.08951, 0.01595, 0.003925, 1.040, -0.1349, 16.700, 263.05),
    (351.461, 0.03097, 0.02604, 0.09408, 0.01195, 0.002938, 0.711, -0.3960, 16.700, 281.02),
]
T_DESAIN = 538.0          # MS & RH desain (C)
RH_DP_DESAIN = 10.0       # % pressure loss reheater desain
PB_DESAIN = 7.0           # back pressure desain (kPa a)
FW_RULE = 0.035           # estimasi dampak final FW temp: % THR per C (rule of thumb)


def koef(P_mw, i):
    """Interpolasi linier koefisien koreksi terhadap beban (dibatasi di ujung)."""
    k = KOEF_KOREKSI
    if P_mw <= k[0][0]:
        return k[0][i]
    if P_mw >= k[-1][0]:
        return k[-1][i]
    for a, b in zip(k[:-1], k[1:]):
        if a[0] <= P_mw <= b[0]:
            f = (P_mw - a[0]) / (b[0] - a[0])
            return a[i] + f * (b[i] - a[i])


def baseline(P_mw, idx):
    """Interpolasi kuadratik (Lagrange) baseline komisioning pada daya P_mw."""
    xs = [b[0] for b in BASELINE_KOMISIONING]
    ys = [b[idx] for b in BASELINE_KOMISIONING]
    tot = 0.0
    for i in range(3):
        li = 1.0
        for j in range(3):
            if j != i:
                li *= (P_mw - xs[j]) / (xs[i] - xs[j])
        tot += ys[i] * li
    return tot

MW_H2O = 0.01801528  # kg/mol
KCAL = 4.1868


# ----------------------------------------------------------------------------
# PROPERTI AIR/UAP (IDAES IAPWS-95)
# ----------------------------------------------------------------------------
class Steam:
    """Pembungkus sifat air/uap IAPWS-95 dari IDAES. Satuan: MPa, degC, kJ/kg, kJ/kg.K"""

    def __init__(self):
        import idaes  # noqa: F401  (mengaktifkan path solver/library IDAES)
        import pyomo.environ as pyo
        from pyomo.environ import units as u
        from idaes.core import FlowsheetBlock
        from idaes.models.properties import iapws95

        self.pyo, self.u, self.iapws95 = pyo, u, iapws95
        m = pyo.ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.prop = iapws95.Iapws95ParameterBlock()
        m.fs.sb = m.fs.prop.build_state_block([0], defined_state=True)
        self.sb = m.fs.sb[0]
        self.sb.flow_mol.fix(1.0)
        self.m = m

    def h_pt(self, P, T):
        """Entalpi dari tekanan (MPa a) dan suhu (degC)."""
        h = self.iapws95.htpx(T=(T + 273.15) * self.u.K, P=P * 1e6 * self.u.Pa)
        return self.pyo.value(h) / MW_H2O / 1000.0

    def state(self, P, h):
        """(T degC, s kJ/kg.K, fraksi uap) dari tekanan dan entalpi."""
        self.sb.pressure.fix(P * 1e6)
        self.sb.enth_mol.fix(h * 1000.0 * MW_H2O)
        v = self.pyo.value
        return (v(self.sb.temperature) - 273.15,
                v(self.sb.entr_mol) / MW_H2O / 1000.0,
                v(self.sb.vapor_frac))

    def tsat(self, P):
        self.sb.pressure.fix(P * 1e6)
        self.sb.enth_mol.fix(2000e3 * MW_H2O)
        try:
            return self.pyo.value(self.sb.temperature_sat) - 273.15
        except Exception:
            hf = self.pyo.value(self.iapws95.htpx(P=P * 1e6 * self.u.Pa, x=0)) / MW_H2O / 1000.0
            return self.state(P, hf)[0]

    def h_ps(self, P, s):
        """Entalpi isentropik: cari h pada tekanan P dengan entropi s (bisection)."""
        lo, hi = 30.0, 4200.0
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            if self.state(P, mid)[1] < s:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)


# ----------------------------------------------------------------------------
# BACA DATA EXCEL PT
# ----------------------------------------------------------------------------
def _norm(s):
    return " ".join(str(s).split())


def read_pt(path):
    import openpyxl
    warnings.filterwarnings("ignore")
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    d = {}
    for row in wb["2a.Input Resume"].iter_rows(values_only=True):
        if row and len(row) > 4 and row[1] and isinstance(row[4], (int, float)):
            k = _norm(row[1])
            d.setdefault(k, float(row[4]))   # ambil kemunculan pertama

    def cell(sheet, c):
        try:
            v = wb[sheet][c].value
            return float(v) if isinstance(v, (int, float)) else None
        except Exception:
            return None

    d["_GCV"] = cell("21. Heat Balance", "BH30")
    # GCV as-received dari sheet lab (lebih andal; letak BH30 berbeda antar file/unit)
    try:
        for row in wb["7.Input Lab BB"].iter_rows(min_row=1, max_row=30, values_only=True):
            if row and any(isinstance(c, str) and "Higher Heating Value (AR)" in c for c in row):
                v = row[4] if len(row) > 4 else None
                if isinstance(v, (int, float)) and 2000 < v < 8000:
                    d["_GCV"] = float(v)
                break
    except Exception:
        pass
    d["_THR_SHEET_CORR"] = cell("21. Heat Balance", "H72")
    d["_THR_SHEET_UNCORR"] = cell("16.HeatRate Calc.", "E216")
    d["_ETA_BOILER_HL"] = cell("9.η Boiler Heat Loss", "E51")
    d["_MS_SHEET"] = cell("16.HeatRate Calc.", "E113")
    d["_MAKEUP_TOTAL_SHEET"] = cell("16.HeatRate Calc.", "E110")
    a, b = cell("15.BFPT", "E27"), cell("15.BFPT", "F27")
    d["_BFP_TORQUE_KW"] = (a or 0) + (b or 0)
    return d


REQUIRED = [
    "Generator (Measured) Output power", "Exitation Power",
    "Main Steam Pressure", "Main Steam Temperature", "Main Steam Flow",
    "Cold Reheat Pressure", "Cold Reheat Temperature",
    "Reheater Steam Pressure", "Reheater Steam Temperature",
    "IP Turbine Exhaust Steam Pressure", "IP Turbine Exhaust Steam Temperature",
    "LP Turbine Exhaust Steam Pressure",
    "Super Heater Spray Water Flow 1st", "Super Heater Spray Water Flow 2nd",
    "Super Heater Spray Water Temperature 1st",
    "Reheater Spray Water Flow 1st", "Reheater Spray Water Flow 2nd",
    "Reheater Spray Water Temperature 1st", "Reheater Spray Water Pressure",
    "Feed Water Flow", "Feed Water Pressure", "Condensate Water Flow",
    "Condensate Water Pressure", "Makeup Water Flow",
    "Inlet Water of 1st HP Heater Temperature", "Inlet Water of 2nd HP Heater Temperature",
    "Inlet Water of 3rd HP Heater Temperature", "Inlet Water of Dearator Temperature",
    "Inlet Water of 5th LP Heater Temperature", "Inlet Water of 6th LP Heater Temperature",
    "Inlet Water of 8th LP Heater Temperature",
    "Outlet Water of 1st HP Heater Temperature", "Outlet Water of 2nd HP Heater Temperature",
    "Outlet Water of 3rd HP Heater Temperature", "Outlet Water of Dearator Temperature",
    "Outlet Water of 5th LP Heater Temperature",
    "Drain Water of 1st HP Heater Temperature", "Drain Water of 2th HP Heater Temperature",
    "Drain Water of 3rd HP Heater Temperature", "Drain Water of 5 th HP Heater Temperature",
    "Drain Water of 6 th HP Heater Temperature", "Drain Water of 8 th HP Heater Temperature",
    "Extraction Steam to HPH 1 Press", "Extraction Steam to HPH 2 Press",
    "Extraction Steam to HPH 3 Press", "Extraction Steam to LPH 5 Press",
    "Extraction Steam to LPH 6 Press", "Extraction Steam to LPH 7 Press",
    "Extraction Steam to LPH 8 Press",
    "1st Extraction Temperature", "2nd Extraction Steam Temperature",
    "3rd Extraction Steam Temperature", "5th Extraction Steam Temperature",
    "6th Extraction Steam Temperature",
    "Total Coal Consumption", "Inlet Pressure FW A",
]


# ----------------------------------------------------------------------------
# PERHITUNGAN
# ----------------------------------------------------------------------------
def analyze(d, st, cfg=CFG):
    W = []  # catatan/peringatan
    miss = [k for k in REQUIRED if k not in d]
    if miss:
        raise KeyError("Data tidak ditemukan: " + ", ".join(miss))

    patm = cfg["PATM_KPA"] / 1000.0
    g = lambda v: v + patm                          # MPa g -> MPa a
    vac = lambda v: (cfg["PATM_KPA"] + v) / 1000.0  # kPa g -> MPa a
    tph = lambda v: v / 3.6                         # t/h -> kg/s

    # ---- tekanan absolut
    P_ms = g(d["Main Steam Pressure"])
    P_x1 = g(d["Extraction Steam to HPH 1 Press"])
    P_crh = g(d["Cold Reheat Pressure"])
    P_x2 = g(d["Extraction Steam to HPH 2 Press"])
    P_hrh = g(d["Reheater Steam Pressure"])
    P_x3 = g(d["Extraction Steam to HPH 3 Press"])
    P_ipx = g(d["IP Turbine Exhaust Steam Pressure"])
    P_x5 = g(d["Extraction Steam to LPH 5 Press"])
    P_x6 = g(d["Extraction Steam to LPH 6 Press"])
    P_x7 = vac(d["Extraction Steam to LPH 7 Press"])
    P_x8 = vac(d["Extraction Steam to LPH 8 Press"])
    P_cond = vac(d["LP Turbine Exhaust Steam Pressure"])
    P_fw = g(d["Feed Water Pressure"])
    P_c = g(d["Condensate Water Pressure"])
    P_rhs = g(d["Reheater Spray Water Pressure"])
    P_bfp_in = g(d["Inlet Pressure FW A"])

    if not (P_x8 < P_x7 < P_x6 < P_x5 < P_ipx):
        W.append("Urutan tekanan ekstraksi LP tidak monoton - cek LPH5-8")

    # ---- entalpi uap
    def steam(P, T, nama):
        ts = st.tsat(P)
        if T < ts + 1.0:
            W.append(f"{nama}: T {T:.1f} <= Tsat {ts:.1f} C (tidak superheat)")
        return st.h_pt(P, max(T, ts + 1.0))

    def liq(P, T, nama):
        ts = st.tsat(P)
        if T > ts - 0.3:
            W.append(f"{nama}: T {T:.1f} >= Tsat {ts:.1f} C (dibatasi)")
            T = ts - 0.3
        return st.h_pt(P, T)

    h_ms = steam(P_ms, d["Main Steam Temperature"], "MS")
    h_x1 = steam(P_x1, d["1st Extraction Temperature"], "EXT1")
    h_crh = steam(P_crh, d["Cold Reheat Temperature"], "CRH")
    h_x2 = steam(P_x2, d["2nd Extraction Steam Temperature"], "EXT2")
    h_hrh = steam(P_hrh, d["Reheater Steam Temperature"], "HRH")
    h_x3 = steam(P_x3, d["3rd Extraction Steam Temperature"], "EXT3")
    h_ipx = steam(P_ipx, d["IP Turbine Exhaust Steam Temperature"], "IP exhaust")
    h_x4 = h_ipx
    h_x5 = steam(P_x5, d["5th Extraction Steam Temperature"], "EXT5")
    h_x6 = steam(P_x6, d["6th Extraction Steam Temperature"], "EXT6")

    # ---- entalpi air
    h_fw1o = liq(P_fw, d["Outlet Water of 1st HP Heater Temperature"], "FW out HPH1")
    h_fw1i = liq(P_fw, d["Inlet Water of 1st HP Heater Temperature"], "FW in HPH1")
    h_fw2o = liq(P_fw, d["Outlet Water of 2nd HP Heater Temperature"], "FW out HPH2")
    h_fw2i = liq(P_fw, d["Inlet Water of 2nd HP Heater Temperature"], "FW in HPH2")
    h_fw3o = liq(P_fw, d["Outlet Water of 3rd HP Heater Temperature"], "FW out HPH3")
    h_fw3i = liq(P_fw, d["Inlet Water of 3rd HP Heater Temperature"], "FW in HPH3")
    dp = cfg["DRAIN_DP"]
    hd1 = liq(P_x1 * dp, d["Drain Water of 1st HP Heater Temperature"], "Drain HPH1")
    hd2 = liq(P_x2 * dp, d["Drain Water of 2th HP Heater Temperature"], "Drain HPH2")
    hd3 = liq(P_x3 * dp, d["Drain Water of 3rd HP Heater Temperature"], "Drain HPH3")
    h_cda = liq(P_c, d["Inlet Water of Dearator Temperature"], "Kondensat masuk DA")
    h_dao = liq(P_ipx * dp, d["Outlet Water of Dearator Temperature"], "Outlet DA")
    h5o = liq(P_c, d["Outlet Water of 5th LP Heater Temperature"], "Out LPH5")
    h5i = liq(P_c, d["Inlet Water of 5th LP Heater Temperature"], "In LPH5 / Out LPH6")
    h6o = h5i
    h6i = liq(P_c, d["Inlet Water of 6th LP Heater Temperature"], "In LPH6 / Out LPH7")
    h8i = liq(P_c, d["Inlet Water of 8th LP Heater Temperature"], "In LPH8")
    hd5 = liq(P_x5 * dp, d["Drain Water of 5 th HP Heater Temperature"], "Drain LPH5")
    hd6 = liq(P_x6 * dp, d["Drain Water of 6 th HP Heater Temperature"], "Drain LPH6")
    hd8 = liq(P_x8 * dp, d["Drain Water of 8 th HP Heater Temperature"], "Drain LPH8")
    h_sh = liq(P_fw, d["Super Heater Spray Water Temperature 1st"], "Spray SH")
    h_rhs = liq(P_rhs, d["Reheater Spray Water Temperature 1st"], "Spray RH")

    if h6o <= h6i:
        W.append("LPH6: outlet <= inlet (sensor LPH6/LPH7 bermasalah)")

    # ---- efisiensi section (dari P,T terukur)
    def eff(h_in, P_in, h_out, P_out):
        s_in = st.state(P_in, h_in)[1]
        h_is = st.h_ps(P_out, s_in)
        return (h_in - h_out) / (h_in - h_is)

    e = dict(
        HP=eff(h_ms, P_ms, h_crh, P_crh),
        HP1=eff(h_ms, P_ms, h_x1, P_x1),
        HP2=eff(h_x1, P_x1, h_crh, P_crh),
        IP=eff(h_hrh, P_hrh, h_ipx, P_ipx),
        IP1=eff(h_hrh, P_hrh, h_x3, P_x3),
        IP2=eff(h_x3, P_x3, h_ipx, P_ipx),
        LP1=eff(h_ipx, P_ipx, h_x5, P_x5),
        LP2=eff(h_x5, P_x5, h_x6, P_x6),
    )
    for k, v in e.items():
        if not (0.6 < v < 0.96):
            W.append(f"Efisiensi {k} = {v*100:.1f}% di luar wajar - cek sensor P/T")

    # ---- section LP basah (EXT6 -> kondensor), Baumann
    eta_dry = e["LP2"] if cfg["LP_WET_BASE"] == "LP2" else 0.5 * (e["LP1"] + e["LP2"])
    if cfg.get("LP_ETA_OVERRIDE"):
        eta_dry = cfg["LP_ETA_OVERRIDE"]
    if len(sys.argv) > 2:                      # argumen ke-2: efisiensi LP, mis. 0.88
        eta_dry = float(sys.argv[2])
    s6 = st.state(P_x6, h_x6)[1]
    h_is_c = st.h_ps(P_cond, s6)
    eta_w = eta_dry
    for _ in range(30):
        h_elep = h_x6 - eta_w * (h_x6 - h_is_c)
        x_e = min(1.0, st.state(P_cond, h_elep)[2])
        eta_new = eta_dry * (1 - cfg["BAUMANN"] * (1 - 0.5 * (1 + x_e)))
        if abs(eta_new - eta_w) < 1e-6:
            break
        eta_w = eta_new
    h_elep = h_x6 - eta_w * (h_x6 - h_is_c)
    x_e = st.state(P_cond, h_elep)[2]
    h_ueep = h_elep + cfg["EXH_LOSS_KJKG"]
    h_x7 = h_x6 - eta_w * (h_x6 - st.h_ps(P_x7, s6))
    h_x8 = h_x6 - eta_w * (h_x6 - st.h_ps(P_x8, s6))
    h_x78 = 0.5 * (h_x7 + h_x8)
    e["LP3_wet"] = eta_w

    # ---- BFPT (asumsi uap penggerak dari IP exhaust, buang ke kondensor)
    s_ipx = st.state(P_ipx, h_ipx)[1]
    h_bfx = h_ipx - cfg["ETA_BFPT"] * (h_ipx - st.h_ps(P_cond, s_ipx))

    # ---- flow terukur yang tetap dipakai
    Mis = tph(d["Super Heater Spray Water Flow 1st"] + d["Super Heater Spray Water Flow 2nd"])
    Mir = tph(d["Reheater Spray Water Flow 1st"] + d["Reheater Spray Water Flow 2nd"])
    leak = tph(cfg["LEAK_HP_TPH"])
    Pg = d["Generator (Measured) Output power"] * 1000.0      # kW
    Pexc = d["Exitation Power"] * 1000.0
    W_target = Pg / (cfg["ETA_GEN"] * cfg["ETA_MECH"])

    def balance(Mf):
        r = {}
        r["m1"] = Mf * (h_fw1o - h_fw1i) / (h_x1 - hd1)
        r["m2"] = (Mf * (h_fw2o - h_fw2i) - r["m1"] * (hd1 - hd2)) / (h_x2 - hd2)
        r["m3"] = (Mf * (h_fw3o - h_fw3i) - (r["m1"] + r["m2"]) * (hd2 - hd3)) / (h_x3 - hd3)
        mHP = r["m1"] + r["m2"] + r["m3"]
        Mout = Mf + Mis + Mir                     # air keluar DA ke BFP
        r["m4"] = (Mout * h_dao - mHP * hd3 - (Mout - mHP) * h_cda) / (h_x4 - h_cda)
        r["Mc"] = Mout - mHP - r["m4"]
        r["m5"] = r["Mc"] * (h5o - h5i) / (h_x5 - hd5)
        r["m6"] = (r["Mc"] * (h6o - h6i) - r["m5"] * (hd5 - hd6)) / (h_x6 - hd6)
        r["m78"] = (r["Mc"] * (h6i - h8i) - (r["m5"] + r["m6"]) * (hd6 - hd8)) / (h_x78 - hd8)
        W_bfp = Mout * cfg["V_FW"] * (P_fw - P_bfp_in) * 1e3 / cfg["ETA_BFP"]   # kW
        r["W_bfp"] = W_bfp
        r["m_bfpt"] = W_bfp / (cfg["ETA_BFPT_MECH"] * (h_ipx - h_bfx))
        M1 = Mf + Mis - tph(cfg["LEAK_UNACC_TPH"])   # metode komisioning (tanpa make-up)
        M_hp2 = M1 - leak - r["m1"]
        M_crh = M_hp2 - r["m2"]
        M_hrh = M_crh + Mir
        M_ip2 = M_hrh - r["m3"]
        M_lp = M_ip2 - r["m4"] - r["m_bfpt"]
        M_lp2 = M_lp - r["m5"]
        M_lp3 = M_lp2 - r["m6"]
        M_lp4 = M_lp3 - r["m78"]
        r["W_HP"] = (M1 - leak) * (h_ms - h_x1) + M_hp2 * (h_x1 - h_crh)
        r["W_IP"] = M_hrh * (h_hrh - h_x3) + M_ip2 * (h_x3 - h_ipx)
        r["W_LP"] = (M_lp * (h_ipx - h_x5) + M_lp2 * (h_x5 - h_x6)
                     + M_lp3 * (h_x6 - h_x78) + M_lp4 * (h_x78 - h_ueep))
        r["W"] = r["W_HP"] + r["W_IP"] + r["W_LP"]
        r["Q"] = (M1 * h_ms - Mf * h_fw1o - Mis * h_sh
                  + M_hrh * h_hrh - M_crh * h_crh - Mir * h_rhs)
        r.update(Mf=Mf, M1=M1, M_crh=M_crh, M_hrh=M_hrh, M_lp=M_lp, M_cond=M_lp4)
        return r

    # daya poros linear terhadap Mf -> selesaikan langsung
    a, b = balance(200.0), balance(300.0)
    slope = (b["W"] - a["W"]) / 100.0
    Mf = 200.0 + (W_target - a["W"]) / slope
    r = balance(Mf)

    # ---- hasil
    T = 3.6
    coal = d["Total Coal Consumption"] / 3.6
    gcv = d.get("_GCV")
    eta_hl = d.get("_ETA_BOILER_HL")
    thr = r["Q"] * 3600 / (Pg - Pexc) / KCAL
    eta_io = r["Q"] / (coal * gcv * KCAL) if gcv else float("nan")

    # perbandingan dengan baseline komisioning (basis daya terminal Pm, sama dg laporan)
    P_mw = Pg / 1000
    thr_pm_kj = r["Q"] * 3600 / Pg
    thr_base = baseline(P_mw, 1)
    thr_base_c = baseline(P_mw, 2)
    ms_base = baseline(P_mw, 3)
    ms_sheet = (d.get("_MS_SHEET") or float("nan")) / 1000
    mu_sheet = (d.get("_MAKEUP_TOTAL_SHEET") or 0) / 1000

    # ---- koreksi kondisi operasi (metode & koefisien laporan komisioning)
    rc = {
        "Rc_MS_T_%": koef(P_mw, 1) * (T_DESAIN - d["Main Steam Temperature"]),
        "Rc_RH_T_%": koef(P_mw, 2) * (T_DESAIN - d["Reheater Steam Temperature"]),
        "Rc_RH_dP_%": koef(P_mw, 3) * ((P_crh - P_hrh) / P_crh * 100 - RH_DP_DESAIN),
        "Rc_RH_spray_%": koef(P_mw, 4) * Mir * T,
        "Rc_SH_spray_%": koef(P_mw, 5) * Mis * T,
        "Rc_backP_%": koef(P_mw, 6) * (P_cond * 1000 - PB_DESAIN),
        "Rc_MS_P_%": koef(P_mw, 7) * (P_ms - koef(P_mw, 8)),
    }
    fc = 1.0
    for v in rc.values():
        fc *= 1 + v / 100
    thr_c = thr_pm_kj / fc
    fw_def = koef(P_mw, 9) - d["Outlet Water of 1st HP Heater Temperature"]

    if r["m6"] < 0 or r["m78"] < 0:
        W.append("Flow ekstraksi LPH6/7/8 negatif - data LPH6-8 tidak bisa dipakai")

    out = {
        "Pg_MW": Pg / 1000,
        "Mf_rekon_tph": Mf * T,
        "FW_DCS_tph": d["Feed Water Flow"],
        "MS_rekon_tph": r["M1"] * T,
        "MS_DCS_tph": d["Main Steam Flow"],
        "MS_sheet_tph": ms_sheet,
        "MS_sheet_tanpa_makeup_tph": ms_sheet - mu_sheet,
        "MS_baseline_komisioning_tph": ms_base,
        "Kondensat_rekon_tph": r["Mc"] * T,
        "Kondensat_DCS_tph": d["Condensate Water Flow"],
        "CRH_rekon_tph": r["M_crh"] * T,
        "HRH_rekon_tph": r["M_hrh"] * T,
        "Ext_HPH1_tph": r["m1"] * T, "Ext_HPH2_tph": r["m2"] * T,
        "Ext_HPH3_tph": r["m3"] * T, "Ext_DA_tph": r["m4"] * T,
        "Ext_LPH5_tph": r["m5"] * T, "Ext_LPH6_tph": r["m6"] * T,
        "Ext_LPH78_tph": r["m78"] * T, "BFPT_steam_tph": r["m_bfpt"] * T,
        "W_BFP_hitung_MW": r["W_bfp"] / 1000,
        "W_BFP_torque_sheet_MW": d.get("_BFP_TORQUE_KW", 0) / 1000,
        "Spray_SH_tph": Mis * T, "Spray_RH_tph": Mir * T,
        "W_HP_MW": r["W_HP"] / 1000, "W_IP_MW": r["W_IP"] / 1000, "W_LP_MW": r["W_LP"] / 1000,
        "Eff_HP_%": e["HP"] * 100, "Eff_HP1_%": e["HP1"] * 100, "Eff_HP2_%": e["HP2"] * 100,
        "Eff_IP_%": e["IP"] * 100, "Eff_IP1_%": e["IP1"] * 100, "Eff_IP2_%": e["IP2"] * 100,
        "Eff_LP1_%": e["LP1"] * 100, "Eff_LP2_%": e["LP2"] * 100,
        "Eff_LP3_basah_%": e["LP3_wet"] * 100,
        "Kualitas_exhaust_x": x_e,
        "P_kondensor_kPa": P_cond * 1000,
        "THR_rekon_kcal": thr,
        "THR_sheet_uncorr_kcal": d.get("_THR_SHEET_UNCORR") or float("nan"),
        "THR_rekon_basisPm_kJ": thr_pm_kj,
        "THR_komisioning_test_kJ": thr_base,
        "THR_komisioning_koreksi_kJ": thr_base_c,
        "Deviasi_THR_vs_komisioning_%": (thr_pm_kj / thr_base - 1) * 100,
        **rc,
        "Total_koreksi_kondisi_%": (fc - 1) * 100,
        "THR_rekon_terkoreksi_kJ": thr_c,
        "THR_rekon_terkoreksi_kcal": thr_c / KCAL,
        "THR_komisioning_terkoreksi_kcal": thr_base_c / KCAL,
        "Degradasi_terkoreksi_%": (thr_c / thr_base_c - 1) * 100,
        "Defisit_T_FW_vs_komisioning_C": fw_def,
        "Est_porsi_HP_heater_%": max(fw_def, 0) * FW_RULE,
        "Eta_boiler_IO_rekon_%": eta_io * 100,
        "Eta_boiler_HL_%": (eta_hl or float("nan")) * 100,
        "GPHR_rekon_kcal": thr / eta_hl if eta_hl else float("nan"),
        "Catatan": " | ".join(dict.fromkeys(W)),
    }
    return out


# ----------------------------------------------------------------------------
def label_from(path):
    n = os.path.basename(path).replace(".xlsm", "").replace("_", " ")
    low = n.lower()
    if "performance test" in low:
        n = n[low.index("performance test") + len("performance test"):]
    return n.strip()


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    files = sorted(f for f in glob.glob(os.path.join(folder, "*.xlsm"))
                   if "performance" in os.path.basename(f).lower()
                   and not os.path.basename(f).startswith("~$"))
    if not files:
        print("Tidak ada file Performance Test (.xlsm) di", os.path.abspath(folder))
        return
    st = Steam()
    rows = []
    for f in files:
        lab = label_from(f)
        print(f"\n=== {lab} ===")
        try:
            res = analyze(read_pt(f), st)
        except Exception as ex:
            print("  GAGAL:", ex)
            continue
        res = {"Test": lab, **res}
        rows.append(res)
        for k in ("Pg_MW", "Mf_rekon_tph", "FW_DCS_tph", "MS_rekon_tph", "MS_DCS_tph",
                  "MS_sheet_tph", "MS_sheet_tanpa_makeup_tph", "MS_baseline_komisioning_tph",
                  "Kondensat_rekon_tph", "Kondensat_DCS_tph",
                  "Eff_HP_%", "Eff_IP_%", "Eff_LP1_%", "Eff_LP2_%", "Eff_LP3_basah_%",
                  "THR_rekon_kcal", "THR_sheet_uncorr_kcal",
                  "THR_rekon_basisPm_kJ", "THR_komisioning_test_kJ", "Deviasi_THR_vs_komisioning_%",
                  "Rc_MS_P_%", "Rc_MS_T_%", "Rc_RH_T_%", "Rc_RH_dP_%", "Rc_RH_spray_%",
                  "Rc_SH_spray_%", "Rc_backP_%", "Total_koreksi_kondisi_%",
                  "THR_rekon_terkoreksi_kcal", "THR_komisioning_terkoreksi_kcal",
                  "Degradasi_terkoreksi_%", "Defisit_T_FW_vs_komisioning_C", "Est_porsi_HP_heater_%",
                  "Eta_boiler_IO_rekon_%", "Eta_boiler_HL_%"):
            print(f"  {k:24s} {res[k]:10.2f}")
        if res["Catatan"]:
            print("  Catatan:", res["Catatan"])

    if rows:
        outp = os.path.join(folder, "hasil_rekonsiliasi.csv")
        with open(outp, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            for r in rows:
                w.writerow({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})
        print("\nHasil tersimpan:", outp)


if __name__ == "__main__":
    main()
