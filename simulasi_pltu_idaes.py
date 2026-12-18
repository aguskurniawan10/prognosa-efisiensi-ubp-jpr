"""
Tahap 2 - Model simulasi siklus uap PLTU Pelabuhan Ratu Unit 1 di IDAES (flowsheet)
=================================================================================

Topologi (sesuai konfigurasi N350-16.7/538/538, HP-IP combined, LP double flow):

  MS --+--> HP1 --(EXT1->HPH1)--> HP2 --(EXT2->HPH2)--> CRH --+--> RH --+--> IP1 ...
       |                                         spray RH ---^        |
       +--- kebocoran packing N2 (HP->IP) ----------------------------+
  IP1 --(EXT3->HPH3)--> IP2 --+--> DA (EXT4)
                              +--> BFPT --> kondensor
                              +--> LP1 -(EXT5)-> LP2 -(EXT6)-> LP3 -(EXT7)-> LP4 -(EXT8)-> LP5 --> kondensor
  Kondensor -> CEP -> LPH8 -> LPH7 -> LPH6 -> LPH5 -> DA -> BFP -> HPH3 -> HPH2 -> HPH1 -> boiler
  Drain HP heater kaskade 1->2->3->DA ; drain LP heater kaskade 5->6->7->8->kondensor
  Spray SH & RH diambil dari discharge BFP.

Tiap feedwater heater = 2 Heater IDAES (sisi shell & sisi tube) dengan:
  duty shell + duty tube = 0 ;  TTD = Tsat(shell) - T_out_tube ;  DCA = T_drain - T_in_tube

Langkah per test:
  1. Inisialisasi bertahap dari data PT, solve dengan flow main steam tebakan
  2. Solve dengan target daya generator = daya terukur (flow MS dicari)
  3. (opsional) Kalibrasi kebocoran N2 agar suhu IP exhaust = terukur
  4. Skenario what-if pada daya yang sama: N2 diperbaiki, LP +3 poin, vakum 7 kPa, tanpa spray RH

Cara pakai (folder berisi file PT .xlsm dan rekonsiliasi_pt_idaes.py):
  python simulasi_pltu_idaes.py .            -> semua test
  python simulasi_pltu_idaes.py . Oktober    -> hanya file yang namanya mengandung "Oktober"
  python simulasi_pltu_idaes.py . Agustus --viz  -> buka visualisasi flowsheet IDAES di browser
                                                   (perlu: pip install idaes-ui)
"""

import sys
import os
import glob
import csv
import re

import pyomo.environ as pyo
from pyomo.network import Arc

import idaes  # noqa: F401
import idaes.logger as idaeslog
from idaes.core import FlowsheetBlock
from idaes.core.solvers import get_solver
from idaes.core.util.initialization import propagate_state
from idaes.core.util.model_statistics import degrees_of_freedom
from idaes.models.properties import iapws95
from idaes.models.unit_models import Heater
from idaes.models.unit_models.mixer import MomentumMixingType
from idaes.models_extra.power_generation.unit_models.helm import (
    HelmIsentropicTurbine,
    HelmIsentropicCompressor,
    HelmSplitter,
    HelmMixer,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rekonsiliasi_pt_idaes as R  # noqa: E402  (baca data PT & properti uap)

# ----------------------------------------------------------------------------
# PARAMETER MODEL (silakan disesuaikan)
# ----------------------------------------------------------------------------
SIM = dict(
    ETA_IP=0.91,          # efisiensi IP (data IP >100% tidak dipakai)
    ETA_LP=0.72,          # efisiensi LP awal / cadangan bila kalibrasi gagal (hasil kalibrasi unit 1: ~71 %)
    ETA_HP_DATA=True,     # True: efisiensi HP dari data P/T test; False: pakai ETA_HP
    ETA_HP=0.86,
    N2_LEAK_FRAC=0.017,   # kebocoran packing HP->IP (fraksi MS); komisioning 18.7/1089 t/h
    KALIBRASI_N2=False,   # (ditinggalkan: butuh N2 ~14% MS, tidak realistis)
    KALIBRASI_IP=True,    # cari efisiensi IP agar T IP exhaust model = terukur (N2 tetap)
    KALIBRASI_LP_BATUBARA=True,  # cari efisiensi LP agar panas siklus = batubara x GCV x eff boiler HL
    ETA_LP_RENTANG=(0.60, 0.95),
    ETA_IP_RENTANG=(0.80, 0.99),
    ETA_BFP=0.80, ETA_BFPT=0.80, ETA_BFPT_MECH=0.98, ETA_CEP=0.75,
    DP_TUBE_HP=0.30,      # pressure drop sisi air tiap HP heater (MPa)
    DP_TUBE_LP=0.10,      # pressure drop sisi air tiap LP heater (MPa)
    WHATIF=True,
)
MW = 0.01801528
KCAL = 4.1868


def mol(kgps):
    return kgps / MW


def jmol(kjkg):
    return kjkg * 1000.0 * MW


def kjkg(jm):
    return jm / MW / 1000.0


# ----------------------------------------------------------------------------
# DATA TEST -> PARAMETER MODEL
# ----------------------------------------------------------------------------
def prepare(d, st, cfg=R.CFG):
    patm = cfg["PATM_KPA"] / 1000.0
    g = lambda v: v + patm
    vac = lambda v: (cfg["PATM_KPA"] + v) / 1000.0
    p = {}
    P = p["P"] = dict(
        ms=g(d["Main Steam Pressure"]), x1=g(d["Extraction Steam to HPH 1 Press"]),
        crh=g(d["Cold Reheat Pressure"]), hrh=g(d["Reheater Steam Pressure"]),
        x3=g(d["Extraction Steam to HPH 3 Press"]), ipx=g(d["IP Turbine Exhaust Steam Pressure"]),
        x5=g(d["Extraction Steam to LPH 5 Press"]), x6=g(d["Extraction Steam to LPH 6 Press"]),
        x7=vac(d["Extraction Steam to LPH 7 Press"]), x8=vac(d["Extraction Steam to LPH 8 Press"]),
        cond=vac(d["LP Turbine Exhaust Steam Pressure"]), fw=g(d["Feed Water Pressure"]),
        c=g(d["Condensate Water Pressure"]), rhs=g(d["Reheater Spray Water Pressure"]),
    )
    # jaga urutan tekanan LP
    if not (P["cond"] < P["x8"] < P["x7"] < P["x6"]):
        P["x7"] = (P["x6"] * P["cond"]) ** 0.5 * 1.6
        P["x8"] = (P["x7"] * P["cond"]) ** 0.5
    T = p["T"] = dict(
        ms=d["Main Steam Temperature"], hrh=d["Reheater Steam Temperature"],
        crh=d["Cold Reheat Temperature"], ipx=d["IP Turbine Exhaust Steam Temperature"],
        fw1o=d["Outlet Water of 1st HP Heater Temperature"], fw1i=d["Inlet Water of 1st HP Heater Temperature"],
        fw2o=d["Outlet Water of 2nd HP Heater Temperature"], fw2i=d["Inlet Water of 2nd HP Heater Temperature"],
        fw3o=d["Outlet Water of 3rd HP Heater Temperature"], fw3i=d["Inlet Water of 3rd HP Heater Temperature"],
        d1=d["Drain Water of 1st HP Heater Temperature"], d2=d["Drain Water of 2th HP Heater Temperature"],
        d3=d["Drain Water of 3rd HP Heater Temperature"], d5=d["Drain Water of 5 th HP Heater Temperature"],
        d6=d["Drain Water of 6 th HP Heater Temperature"], d7=d.get("Drain Water of 7 th HP Heater Temperature", 70.0),
        d8=d["Drain Water of 8 th HP Heater Temperature"],
        l5o=d["Outlet Water of 5th LP Heater Temperature"], l5i=d["Inlet Water of 5th LP Heater Temperature"],
        l6i=d["Inlet Water of 6th LP Heater Temperature"], l8i=d["Inlet Water of 8th LP Heater Temperature"],
        dao=d["Outlet Water of Dearator Temperature"], sh=d["Super Heater Spray Water Temperature 1st"],
        rhs=d["Reheater Spray Water Temperature 1st"],
    )
    p["Mis"] = (d["Super Heater Spray Water Flow 1st"] + d["Super Heater Spray Water Flow 2nd"]) / 3.6
    p["Mir"] = (d["Reheater Spray Water Flow 1st"] + d["Reheater Spray Water Flow 2nd"]) / 3.6
    p["Pg"] = d["Generator (Measured) Output power"] * 1e6
    p["coal"] = d["Total Coal Consumption"]
    p["gcv"] = d.get("_GCV")
    p["eta_hl"] = d.get("_ETA_BOILER_HL")

    # entalpi titik utama
    h = p["h"] = {}
    h["ms"] = st.h_pt(P["ms"], T["ms"])
    h["crh"] = st.h_pt(P["crh"], max(T["crh"], st.tsat(P["crh"]) + 1))
    h["hrh"] = st.h_pt(P["hrh"], T["hrh"])
    h["rhs"] = st.h_pt(P["rhs"], min(T["rhs"], st.tsat(P["rhs"]) - 1))

    # efisiensi HP dari data
    s_ms = st.state(P["ms"], h["ms"])[1]
    eta_hp = (h["ms"] - h["crh"]) / (h["ms"] - st.h_ps(P["crh"], s_ms))
    p["eta_hp"] = eta_hp if (SIM["ETA_HP_DATA"] and 0.75 < eta_hp < 0.92) else SIM["ETA_HP"]

    # TTD / DCA dari data, dengan nilai default jika tidak masuk akal
    ts = lambda Pext: st.tsat(Pext * R.CFG["DRAIN_DP"])

    def ok(v, lo, hi, dflt):
        return v if lo <= v <= hi else dflt

    p["TTD"] = dict(
        hph1=ok(ts(P["x1"]) - T["fw1o"], -3, 12, 0.0),
        hph2=ok(ts(P["crh"]) - T["fw2o"], -3, 12, 0.0),
        hph3=ok(ts(P["x3"]) - T["fw3o"], -3, 12, 0.0),
        lph5=ok(ts(P["x5"]) - T["l5o"], -1, 12, 3.0),
        lph6=ok(ts(P["x6"]) - T["l5i"], -1, 12, 3.0),
        lph7=3.0, lph8=3.0,
    )
    p["DCA"] = dict(
        hph1=ok(T["d1"] - T["fw1i"], 2, 15, 5.6),
        hph2=ok(T["d2"] - T["fw2i"], 2, 15, 5.6),
        hph3=ok(T["d3"] - T["fw3i"], 2, 15, 5.6),
        lph5=ok(T["d5"] - T["l5i"], 2, 15, 5.6),
        lph6=ok(T["d6"] - T["l6i"], 2, 15, 5.6),
        lph7=5.6,
        lph8=ok(T["d8"] - T["l8i"], 2, 15, 5.6),
    )
    p["F_ms_guess"] = p["Pg"] / 1e6 * 3.15 / 3.6   # kg/s
    return p


# ----------------------------------------------------------------------------
# FLOWSHEET
# ----------------------------------------------------------------------------
HEATERS = ["hph1", "hph2", "hph3", "lph5", "lph6", "lph7", "lph8"]
LPS = ["lp1", "lp2", "lp3", "lp4", "lp5"]
TURBS = ["hp1", "hp2", "ip1", "ip2"] + LPS


def work(u):
    cv = getattr(u, "control_volume", None)
    return cv.work[0] if cv is not None else u.work_mechanical[0]


def build(p):
    m = pyo.ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    fs = m.fs
    fs.prop = iapws95.Iapws95ParameterBlock()
    pp = dict(property_package=fs.prop)
    mm = dict(property_package=fs.prop, momentum_mixing_type=MomentumMixingType.minimize)

    # turbin
    for n in TURBS + ["bfpt"]:
        setattr(fs, n, HelmIsentropicTurbine(**pp))
    fs.cep = HelmIsentropicCompressor(**pp)
    fs.bfp = HelmIsentropicCompressor(**pp)
    # splitter
    for n in ["sp0", "sp1", "sp2", "sp3", "sp5", "sp6", "sp7", "sp8"]:
        setattr(fs, n, HelmSplitter(num_outlets=2, **pp))
    fs.sp4 = HelmSplitter(num_outlets=3, **pp)     # LP / DA / BFPT
    fs.spfw = HelmSplitter(num_outlets=3, **pp)    # FW / spray SH / spray RH
    # mixer
    fs.mixrh = HelmMixer(inlet_list=["crh", "spray"], **mm)
    fs.mixip = HelmMixer(inlet_list=["rh", "leak"], **mm)
    fs.mixc = HelmMixer(inlet_list=["lp", "bfpt", "drain"], **mm)
    fs.da = HelmMixer(inlet_list=["cond", "steam", "drain"], **mm)
    fs.boil = HelmMixer(inlet_list=["fw", "sh"], **mm)
    for n in ["m_hph2", "m_hph3", "m_lph6", "m_lph7", "m_lph8"]:
        setattr(fs, n, HelmMixer(inlet_list=["steam", "drain"], **mm))
    # heater
    fs.rh = Heater(has_pressure_change=True, **pp)
    fs.cond = Heater(has_pressure_change=True, **pp)
    for n in HEATERS:
        setattr(fs, "s_" + n, Heater(has_pressure_change=True, **pp))
        setattr(fs, "t_" + n, Heater(has_pressure_change=True, **pp))

    # koneksi
    A = []

    def arc(name, src, dst):
        setattr(fs, name, Arc(source=src, destination=dst))
        A.append(getattr(fs, name))

    arc("a01", fs.sp0.outlet_1, fs.hp1.inlet)
    arc("a02", fs.sp0.outlet_2, fs.mixip.leak)
    arc("a03", fs.hp1.outlet, fs.sp1.inlet)
    arc("a04", fs.sp1.outlet_1, fs.hp2.inlet)
    arc("a05", fs.sp1.outlet_2, fs.s_hph1.inlet)
    arc("a06", fs.hp2.outlet, fs.sp2.inlet)
    arc("a07", fs.sp2.outlet_1, fs.mixrh.crh)
    arc("a08", fs.sp2.outlet_2, fs.m_hph2.steam)
    arc("a09", fs.mixrh.outlet, fs.rh.inlet)
    arc("a10", fs.rh.outlet, fs.mixip.rh)
    arc("a11", fs.mixip.outlet, fs.ip1.inlet)
    arc("a12", fs.ip1.outlet, fs.sp3.inlet)
    arc("a13", fs.sp3.outlet_1, fs.ip2.inlet)
    arc("a14", fs.sp3.outlet_2, fs.m_hph3.steam)
    arc("a15", fs.ip2.outlet, fs.sp4.inlet)
    arc("a16", fs.sp4.outlet_1, fs.lp1.inlet)
    arc("a17", fs.sp4.outlet_2, fs.da.steam)
    arc("a18", fs.sp4.outlet_3, fs.bfpt.inlet)
    arc("a19", fs.lp1.outlet, fs.sp5.inlet)
    arc("a20", fs.sp5.outlet_1, fs.lp2.inlet)
    arc("a21", fs.sp5.outlet_2, fs.s_lph5.inlet)
    arc("a22", fs.lp2.outlet, fs.sp6.inlet)
    arc("a23", fs.sp6.outlet_1, fs.lp3.inlet)
    arc("a24", fs.sp6.outlet_2, fs.m_lph6.steam)
    arc("a25", fs.lp3.outlet, fs.sp7.inlet)
    arc("a26", fs.sp7.outlet_1, fs.lp4.inlet)
    arc("a27", fs.sp7.outlet_2, fs.m_lph7.steam)
    arc("a28", fs.lp4.outlet, fs.sp8.inlet)
    arc("a29", fs.sp8.outlet_1, fs.lp5.inlet)
    arc("a30", fs.sp8.outlet_2, fs.m_lph8.steam)
    arc("a31", fs.lp5.outlet, fs.mixc.lp)
    arc("a32", fs.bfpt.outlet, fs.mixc.bfpt)
    arc("a33", fs.s_lph8.outlet, fs.mixc.drain)
    arc("a34", fs.mixc.outlet, fs.cond.inlet)
    arc("a35", fs.cond.outlet, fs.cep.inlet)
    arc("a36", fs.cep.outlet, fs.t_lph8.inlet)
    arc("a37", fs.t_lph8.outlet, fs.t_lph7.inlet)
    arc("a38", fs.t_lph7.outlet, fs.t_lph6.inlet)
    arc("a39", fs.t_lph6.outlet, fs.t_lph5.inlet)
    arc("a40", fs.t_lph5.outlet, fs.da.cond)
    arc("a41", fs.s_lph5.outlet, fs.m_lph6.drain)
    arc("a42", fs.m_lph6.outlet, fs.s_lph6.inlet)
    arc("a43", fs.s_lph6.outlet, fs.m_lph7.drain)
    arc("a44", fs.m_lph7.outlet, fs.s_lph7.inlet)
    arc("a45", fs.s_lph7.outlet, fs.m_lph8.drain)
    arc("a46", fs.m_lph8.outlet, fs.s_lph8.inlet)
    arc("a47", fs.s_hph1.outlet, fs.m_hph2.drain)
    arc("a48", fs.m_hph2.outlet, fs.s_hph2.inlet)
    arc("a49", fs.s_hph2.outlet, fs.m_hph3.drain)
    arc("a50", fs.m_hph3.outlet, fs.s_hph3.inlet)
    arc("a51", fs.s_hph3.outlet, fs.da.drain)
    arc("a52", fs.da.outlet, fs.bfp.inlet)
    arc("a53", fs.bfp.outlet, fs.spfw.inlet)
    arc("a54", fs.spfw.outlet_1, fs.t_hph3.inlet)
    arc("a55", fs.t_hph3.outlet, fs.t_hph2.inlet)
    arc("a56", fs.t_hph2.outlet, fs.t_hph1.inlet)
    arc("a57", fs.t_hph1.outlet, fs.boil.fw)
    arc("a58", fs.spfw.outlet_2, fs.boil.sh)
    pyo.TransformationFactory("network.expand_arcs").apply_to(m)
    fs.arc_list = A

    # ---- spesifikasi tetap
    P = p["P"]
    rat = dict(hp1=P["x1"] / P["ms"], hp2=P["crh"] / P["x1"], ip1=P["x3"] / P["hrh"],
               ip2=P["ipx"] / P["x3"], lp1=P["x5"] / P["ipx"], lp2=P["x6"] / P["x5"],
               lp3=P["x7"] / P["x6"], lp4=P["x8"] / P["x7"], lp5=P["cond"] / P["x8"],
               bfpt=P["cond"] / P["ipx"])
    eta = dict(hp1=p["eta_hp"], hp2=p["eta_hp"], ip1=SIM["ETA_IP"], ip2=SIM["ETA_IP"],
               bfpt=SIM["ETA_BFPT"], **{n: SIM["ETA_LP"] for n in LPS})
    for n, r in rat.items():
        u = getattr(fs, n)
        u.ratioP[0].fix(r)
        u.efficiency_isentropic[0].fix(eta[n])
    fs.cep.ratioP[0].fix(P["c"] / P["cond"])
    fs.cep.efficiency_isentropic[0].fix(SIM["ETA_CEP"])
    fs.bfp.ratioP[0].fix(P["fw"] / P["ipx"])
    fs.bfp.efficiency_isentropic[0].fix(SIM["ETA_BFP"])

    fs.rh.deltaP[0].fix((P["hrh"] - P["crh"]) * 1e6)
    fs.cond.deltaP[0].fix(0.0)
    ext = dict(hph1=P["x1"], hph2=P["crh"], hph3=P["x3"], lph5=P["x5"], lph6=P["x6"],
               lph7=P["x7"], lph8=P["x8"])
    for n in HEATERS:
        getattr(fs, "s_" + n).deltaP[0].fix(-(1 - R.CFG["DRAIN_DP"]) * ext[n] * 1e6)
        dpt = SIM["DP_TUBE_HP"] if n.startswith("hph") else SIM["DP_TUBE_LP"]
        getattr(fs, "t_" + n).deltaP[0].fix(-dpt * 1e6)

    # sumber: main steam & spray RH
    fs.sp0.inlet.flow_mol[0].fix(mol(p["F_ms_guess"]))
    fs.sp0.inlet.enth_mol[0].fix(jmol(p["h"]["ms"]))
    fs.sp0.inlet.pressure[0].fix(P["ms"] * 1e6)
    fs.sp0.split_fraction[0, "outlet_2"].fix(SIM["N2_LEAK_FRAC"])
    fs.F_rh = pyo.Param(initialize=mol(p["Mir"]), mutable=True)
    fs.F_sh = pyo.Param(initialize=mol(p["Mis"]), mutable=True)
    fs.mixrh.spray.flow_mol[0].fix(mol(p["Mir"]))
    fs.mixrh.spray.enth_mol[0].fix(jmol(p["h"]["rhs"]))
    fs.mixrh.spray.pressure[0].fix(P["rhs"] * 1e6)

    # ---- persamaan penghubung
    fs.T_hrh = pyo.Param(initialize=p["T"]["hrh"] + 273.15, mutable=True)
    fs.c_rhT = pyo.Constraint(expr=fs.rh.control_volume.properties_out[0].temperature == fs.T_hrh)
    po = fs.cond.control_volume.properties_out[0]
    fs.c_cond = pyo.Constraint(expr=po.enth_mol == po.enth_mol_sat_phase["Liq"])
    fs.c_da = pyo.Constraint(expr=fs.da.mixed_state[0].enth_mol
                             == fs.da.mixed_state[0].enth_mol_sat_phase["Liq"])
    fs.c_bfpt = pyo.Constraint(expr=-work(fs.bfpt) * SIM["ETA_BFPT_MECH"] == work(fs.bfp))
    fs.c_sh = pyo.Constraint(expr=fs.spfw.outlet_2.flow_mol[0] == fs.F_sh)
    fs.c_rh = pyo.Constraint(expr=fs.spfw.outlet_3.flow_mol[0] == fs.F_rh)

    fs.TTD = pyo.Param(HEATERS, initialize=p["TTD"], mutable=True)
    fs.DCA = pyo.Param(HEATERS, initialize=p["DCA"], mutable=True)

    def _duty(b, n):
        return getattr(fs, "s_" + n).heat_duty[0] + getattr(fs, "t_" + n).heat_duty[0] == 0

    def _ttd(b, n):
        s, t = getattr(fs, "s_" + n), getattr(fs, "t_" + n)
        return (s.control_volume.properties_out[0].temperature_sat
                - t.control_volume.properties_out[0].temperature == fs.TTD[n])

    def _dca(b, n):
        s, t = getattr(fs, "s_" + n), getattr(fs, "t_" + n)
        return (s.control_volume.properties_out[0].temperature
                - t.control_volume.properties_in[0].temperature == fs.DCA[n])

    fs.c_duty = pyo.Constraint(HEATERS, rule=_duty)
    fs.c_ttd = pyo.Constraint(HEATERS, rule=_ttd)
    fs.c_dca = pyo.Constraint(HEATERS, rule=_dca)

    # ---- daya & heat rate
    fs.exh_loss = pyo.Param(initialize=jmol(R.CFG["EXH_LOSS_KJKG"]), mutable=True)
    fs.eta_gm = pyo.Param(initialize=R.CFG["ETA_GEN"] * R.CFG["ETA_MECH"], mutable=True)
    fs.gen = pyo.Expression(expr=(-sum(work(getattr(fs, n)) for n in TURBS)
                                  - fs.exh_loss * fs.lp5.outlet.flow_mol[0]) * fs.eta_gm)
    fs.Q = pyo.Expression(expr=fs.sp0.inlet.flow_mol[0] * fs.sp0.inlet.enth_mol[0]
                          - fs.boil.outlet.flow_mol[0] * fs.boil.outlet.enth_mol[0]
                          + fs.rh.heat_duty[0])
    fs.P_target = pyo.Param(initialize=p["Pg"], mutable=True)
    fs.c_power = pyo.Constraint(expr=fs.gen * 1e-6 == fs.P_target * 1e-6)
    fs.c_power.deactivate()
    fs.T_ipx_meas = pyo.Param(initialize=p["T"]["ipx"] + 273.15, mutable=True)
    fs.c_ipxT = pyo.Constraint(expr=fs.ip2.control_volume.properties_out[0].temperature
                               == fs.T_ipx_meas)
    fs.c_ipxT.deactivate()
    # efisiensi seragam (IP1=IP2, LP1..LP5 sama) untuk kalibrasi
    fs.c_ip_eq = pyo.Constraint(expr=fs.ip2.efficiency_isentropic[0] == fs.ip1.efficiency_isentropic[0])
    fs.c_ip_eq.deactivate()
    fs.c_lp_eq = pyo.Constraint(LPS[1:], rule=lambda b, n: getattr(fs, n).efficiency_isentropic[0]
                                == fs.lp1.efficiency_isentropic[0])
    fs.c_lp_eq.deactivate()
    q_t = 0.0
    if p.get("gcv") and p.get("eta_hl"):
        q_t = p["coal"] / 3.6 * p["gcv"] * KCAL * 1000 * p["eta_hl"]   # W
    fs.Q_target = pyo.Param(initialize=q_t, mutable=True)
    fs.c_coal = pyo.Constraint(expr=fs.Q * 1e-6 == fs.Q_target * 1e-6)
    fs.c_coal.deactivate()
    return m


# ----------------------------------------------------------------------------
# INISIALISASI BERTAHAP
# ----------------------------------------------------------------------------
SPLIT_GUESS = dict(sp1=0.075, sp2=0.07, sp3=0.05, sp5=0.045, sp6=0.04, sp7=0.035, sp8=0.035)


def initialize(m, p, st):
    fs = m.fs
    lvl = idaeslog.WARNING
    P, T = p["P"], p["T"]
    pr = lambda a: propagate_state(arc=a)

    def init(u):
        u.initialize(outlvl=lvl)

    def heater_init(u, h_out_kjkg):
        cv = u.control_volume.properties_in[0]
        F = pyo.value(u.inlet.flow_mol[0])
        u.heat_duty[0].fix(F * (jmol(h_out_kjkg) - pyo.value(u.inlet.enth_mol[0])))
        init(u)

    for n, g in SPLIT_GUESS.items():
        getattr(fs, n).split_fraction[0, "outlet_2"].fix(g)
    fs.sp4.split_fraction[0, "outlet_2"].fix(0.05)
    fs.sp4.split_fraction[0, "outlet_3"].fix(0.045)
    Ftot = p["F_ms_guess"] + p["Mir"]
    fs.spfw.split_fraction[0, "outlet_2"].fix(p["Mis"] / Ftot)
    fs.spfw.split_fraction[0, "outlet_3"].fix(max(p["Mir"], 1e-3) / Ftot)

    # jalur uap
    init(fs.sp0); pr(fs.a01); pr(fs.a02)
    init(fs.hp1); pr(fs.a03)
    init(fs.sp1); pr(fs.a04); pr(fs.a05)
    init(fs.hp2); pr(fs.a06)
    init(fs.sp2); pr(fs.a07); pr(fs.a08)
    init(fs.mixrh); pr(fs.a09)
    heater_init(fs.rh, p["h"]["hrh"]); pr(fs.a10)
    init(fs.mixip); pr(fs.a11)
    init(fs.ip1); pr(fs.a12)
    init(fs.sp3); pr(fs.a13); pr(fs.a14)
    init(fs.ip2); pr(fs.a15)
    init(fs.sp4); pr(fs.a16); pr(fs.a17); pr(fs.a18)
    init(fs.lp1); pr(fs.a19); init(fs.sp5); pr(fs.a20); pr(fs.a21)
    init(fs.lp2); pr(fs.a22); init(fs.sp6); pr(fs.a23); pr(fs.a24)
    init(fs.lp3); pr(fs.a25); init(fs.sp7); pr(fs.a26); pr(fs.a27)
    init(fs.lp4); pr(fs.a28); init(fs.sp8); pr(fs.a29); pr(fs.a30)
    init(fs.lp5); pr(fs.a31)
    init(fs.bfpt); pr(fs.a32)

    def h_liq(Pm, Tc):
        return st.h_pt(Pm, min(Tc, st.tsat(Pm) - 0.5))

    dp = R.CFG["DRAIN_DP"]
    # shell LP heater (kaskade drain 5 -> 8)
    heater_init(fs.s_lph5, h_liq(P["x5"] * dp, T["d5"])); pr(fs.a41)
    init(fs.m_lph6); pr(fs.a42)
    heater_init(fs.s_lph6, h_liq(P["x6"] * dp, T["d6"])); pr(fs.a43)
    init(fs.m_lph7); pr(fs.a44)
    heater_init(fs.s_lph7, h_liq(P["x7"] * dp, min(T["d7"], T["d6"] - 5))); pr(fs.a45)
    init(fs.m_lph8); pr(fs.a46)
    heater_init(fs.s_lph8, h_liq(P["x8"] * dp, T["d8"])); pr(fs.a33)
    # kondensor & CEP
    init(fs.mixc); pr(fs.a34)
    heater_init(fs.cond, h_liq(P["cond"], st.tsat(P["cond"]) - 0.3)); pr(fs.a35)
    init(fs.cep); pr(fs.a36)
    # tube LP heater (air 8 -> 5)
    tts = lambda Pe, n: st.tsat(Pe * dp) - p["TTD"][n]
    heater_init(fs.t_lph8, st.h_pt(P["c"], tts(P["x8"], "lph8"))); pr(fs.a37)
    heater_init(fs.t_lph7, st.h_pt(P["c"], tts(P["x7"], "lph7"))); pr(fs.a38)
    heater_init(fs.t_lph6, st.h_pt(P["c"], tts(P["x6"], "lph6"))); pr(fs.a39)
    heater_init(fs.t_lph5, st.h_pt(P["c"], tts(P["x5"], "lph5"))); pr(fs.a40)
    # shell HP heater (kaskade drain 1 -> 3 -> DA)
    heater_init(fs.s_hph1, h_liq(P["x1"] * dp, T["d1"])); pr(fs.a47)
    init(fs.m_hph2); pr(fs.a48)
    heater_init(fs.s_hph2, h_liq(P["crh"] * dp, T["d2"])); pr(fs.a49)
    init(fs.m_hph3); pr(fs.a50)
    heater_init(fs.s_hph3, h_liq(P["x3"] * dp, T["d3"])); pr(fs.a51)
    # DA, BFP, tube HP heater, boiler
    init(fs.da); pr(fs.a52)
    init(fs.bfp); pr(fs.a53)
    init(fs.spfw); pr(fs.a54); pr(fs.a58)
    heater_init(fs.t_hph3, st.h_pt(P["fw"], tts(P["x3"], "hph3"))); pr(fs.a55)
    heater_init(fs.t_hph2, st.h_pt(P["fw"], tts(P["crh"], "hph2"))); pr(fs.a56)
    heater_init(fs.t_hph1, st.h_pt(P["fw"], tts(P["x1"], "hph1"))); pr(fs.a57)
    init(fs.boil)

    # lepas variabel yang ditentukan oleh persamaan penghubung
    for n in SPLIT_GUESS:
        getattr(fs, n).split_fraction[0, "outlet_2"].unfix()
    for sp in (fs.sp4, fs.spfw):
        sp.split_fraction[0, "outlet_2"].unfix()
        sp.split_fraction[0, "outlet_3"].unfix()
    fs.rh.heat_duty[0].unfix()
    fs.cond.heat_duty[0].unfix()
    for n in HEATERS:
        getattr(fs, "s_" + n).heat_duty[0].unfix()
        getattr(fs, "t_" + n).heat_duty[0].unfix()


def _ipopt_log(path):
    """Ringkasan log IPOPT: iterasi, constraint violation & dual infeasibility akhir."""
    out = {}
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            txt = fh.read()
    except OSError:
        return out
    pats = dict(iter=r"Number of Iterations\.*:\s*(\d+)",
                viol=r"Constraint violation\.*:\s*\S+\s+(\S+)",
                dual=r"Dual infeasibility\.*:\s*\S+\s+(\S+)",
                nlp_err=r"Overall NLP error\.*:\s*\S+\s+(\S+)")
    for k, p in pats.items():
        mm = re.findall(p, txt)
        if mm:
            out[k] = int(mm[-1]) if k == "iter" else float(mm[-1])
    return out


SOLVER_EXTRA = {}   # opsi IPOPT tambahan (mis. {"max_cpu_time": 60} untuk kurva/sweep dari dashboard)


def solve(m, label=""):
    import tempfile
    fd, logf = tempfile.mkstemp(suffix="_ipopt.log")
    os.close(fd)
    solver = get_solver(options={"max_iter": 400, "output_file": logf, **SOLVER_EXTRA})
    dof = degrees_of_freedom(m)
    if dof != 0:
        raise RuntimeError(f"[{label}] degrees of freedom = {dof} (harus 0)")
    res = solver.solve(m, tee=False)
    ok = pyo.check_optimal_termination(res)
    info = dict(label=label, termination=str(res.solver.termination_condition), dof=dof,
                waktu_s=getattr(res.solver, "time", None), **_ipopt_log(logf))
    try:
        os.remove(logf)
    except OSError:
        pass
    m._solve_info = info
    hist = getattr(m, "_solve_hist", None)
    if hist is None:
        hist = m._solve_hist = []
    hist.append(info)
    if not ok:
        raise RuntimeError(f"[{label}] solver gagal: {res.solver.termination_condition}")
    return res


# ----------------------------------------------------------------------------
# HASIL
# ----------------------------------------------------------------------------
def results(m, p):
    fs = m.fs
    v = pyo.value
    tph = lambda port: v(port.flow_mol[0]) * MW * 3.6
    Tout = lambda u: v(u.control_volume.properties_out[0].temperature) - 273.15
    gen = v(fs.gen)
    Q = v(fs.Q)
    thr = Q / gen * 3600 / KCAL
    r = {
        "Daya_MW": gen / 1e6,
        "MS_tph": tph(fs.sp0.inlet),
        "FW_tph": tph(fs.t_hph1.outlet),
        "N2_bocor_tph": tph(fs.sp0.outlet_2),
        "THR_kcal": thr,
        "T_FW_akhir_model_C": Tout(fs.t_hph1), "T_FW_akhir_ukur_C": p["T"]["fw1o"],
        "T_IPexh_model_C": Tout(fs.ip2), "T_IPexh_ukur_C": p["T"]["ipx"],
        "T_out_LPH5_model_C": Tout(fs.t_lph5), "T_out_LPH5_ukur_C": p["T"]["l5o"],
        "Ext_HPH1_tph": tph(fs.sp1.outlet_2), "Ext_HPH2_tph": tph(fs.sp2.outlet_2),
        "Ext_HPH3_tph": tph(fs.sp3.outlet_2), "Ext_DA_tph": tph(fs.sp4.outlet_2),
        "BFPT_tph": tph(fs.sp4.outlet_3), "Ext_LPH5_tph": tph(fs.sp5.outlet_2),
        "Ext_LPH6_tph": tph(fs.sp6.outlet_2), "Ext_LPH7_tph": tph(fs.sp7.outlet_2),
        "Ext_LPH8_tph": tph(fs.sp8.outlet_2), "Uap_ke_kondensor_tph": tph(fs.lp5.outlet),
        "W_HP_MW": -(v(work(fs.hp1)) + v(work(fs.hp2))) / 1e6,
        "W_IP_MW": -(v(work(fs.ip1)) + v(work(fs.ip2))) / 1e6,
        "W_LP_MW": -sum(v(work(getattr(fs, n))) for n in LPS) / 1e6,
        "W_BFP_MW": v(work(fs.bfp)) / 1e6,
        "Duty_kondensor_MW": -v(fs.cond.heat_duty[0]) / 1e6,
        "Q_siklus_MW": Q / 1e6,
        "Eff_HP_%": v(fs.hp1.efficiency_isentropic[0]) * 100,
        "Eff_IP_%": v(fs.ip1.efficiency_isentropic[0]) * 100,
        "Eff_LP_%": v(fs.lp1.efficiency_isentropic[0]) * 100,
        "Batubara_ukur_tph": p["coal"],
    }
    if p.get("gcv") and p.get("eta_hl"):
        r["Batubara_model_tph"] = Q * 3600 / (p["eta_hl"] * p["gcv"] * KCAL) / 1000 / 1000
    return r


def coal_delta(thr_new, thr_base, p):
    """Selisih batubara (t/h) pada daya sama untuk selisih THR (kcal/kWh)."""
    if not (p.get("gcv") and p.get("eta_hl")):
        return float("nan")
    return (thr_new - thr_base) * p["Pg"] / 1000 / p["eta_hl"] / p["gcv"] / 1000


# ----------------------------------------------------------------------------
# SKENARIO WHAT-IF (pada daya generator tetap)
# ----------------------------------------------------------------------------
def scenarios(p):
    P = p["P"]

    def n2(m):
        m.fs.sp0.split_fraction[0, "outlet_2"].fix(0.005)

    def lp3(m):
        for n in LPS:
            u = getattr(m.fs, n)
            u.efficiency_isentropic[0].fix(pyo.value(u.efficiency_isentropic[0]) + 0.03)

    def vak7(m):
        Pc = 0.007
        m.fs.lp5.ratioP[0].fix(Pc / P["x8"])
        m.fs.bfpt.ratioP[0].fix(Pc / P["ipx"])
        m.fs.cep.ratioP[0].fix(P["c"] / Pc)

    def norh(m):
        small = mol(0.01)
        m.fs.F_rh.set_value(small)
        m.fs.mixrh.spray.flow_mol[0].fix(small)

    def lp88(m):
        for n in LPS:
            getattr(m.fs, n).efficiency_isentropic[0].fix(0.88)

    return [("Kebocoran N2 -> 0.5% MS", n2), ("Efisiensi LP +3 poin", lp3),
            ("Efisiensi LP kembali 88%", lp88),
            ("Back pressure 7 kPa", vak7), ("Tanpa spray RH", norh)]


def calibrate_model(m, kal_ip=None, kal_lp=None):
    """Kalibrasi efisiensi IP (T IP exhaust) dan LP (neraca batubara). Return teks ringkas."""
    kal_ip = SIM["KALIBRASI_IP"] if kal_ip is None else kal_ip
    kal_lp = SIM["KALIBRASI_LP_BATUBARA"] if kal_lp is None else kal_lp
    calib = []

    def calibrate(name, unfix_vars, acts, rng, getval):
        """Lepas variabel, aktifkan persamaan kalibrasi; kembalikan jika gagal/tidak wajar."""
        saved = [(vv, pyo.value(vv)) for vv in unfix_vars]
        for vv in unfix_vars:
            vv.unfix()
        for c in acts:
            c.activate()
        try:
            solve(m, name)
            val = getval()
            if not (rng[0] <= val <= rng[1]):
                raise RuntimeError(f"hasil {val:.3f} di luar rentang {rng}")
            calib.append(f"{name}: {val*100:.1f}%")
            ok = True
        except Exception as ex:
            print(f"  {name} dilewati: {ex}")
            for vv, val0 in saved:
                vv.fix(val0)
            ok = False
        for c in acts:
            c.deactivate()
        for vv in unfix_vars:
            vv.fix(pyo.value(vv))
        if not ok:
            solve(m, "ulang setelah kalibrasi gagal")

    fs = m.fs
    if kal_ip:
        calibrate("Kalibrasi efisiensi IP",
                  [fs.ip1.efficiency_isentropic[0], fs.ip2.efficiency_isentropic[0]],
                  [fs.c_ipxT, fs.c_ip_eq], SIM["ETA_IP_RENTANG"],
                  lambda: pyo.value(fs.ip1.efficiency_isentropic[0]))
    if kal_lp and pyo.value(fs.Q_target) > 0:
        calibrate("Kalibrasi efisiensi LP (neraca batubara)",
                  [getattr(fs, n).efficiency_isentropic[0] for n in LPS],
                  [fs.c_coal] + [fs.c_lp_eq[n] for n in LPS[1:]], SIM["ETA_LP_RENTANG"],
                  lambda: pyo.value(fs.lp1.efficiency_isentropic[0]))
    return "; ".join(calib) if calib else "tidak ada"



def base_model(path, st, kal_ip=None, kal_lp=None, eta_ip=None, eta_lp=None):
    """Bangun, inisialisasi, solve pada daya terukur, lalu kalibrasi.
    path: file PT (.xlsm) atau dict data (mis. dari pi_input.read_pi_input).
    eta_ip: efisiensi IP tetap (fraksi) - dipakai bila sensor suhu IP exhaust tidak valid (kal_ip=False)."""
    d = path if isinstance(path, dict) else R.read_pt(path)
    p = prepare(d, st)
    m = build(p)
    if eta_ip:
        for u in (m.fs.ip1, m.fs.ip2):
            u.efficiency_isentropic[0].fix(eta_ip)
    if eta_lp:
        for n in LPS:
            getattr(m.fs, n).efficiency_isentropic[0].fix(eta_lp)
    initialize(m, p, st)
    solve(m, "flow MS tebakan")
    m.fs.sp0.inlet.flow_mol[0].unfix()
    m.fs.c_power.activate()
    solve(m, "target daya")
    calib = calibrate_model(m, kal_ip, kal_lp)
    return m, p, calib


# ----------------------------------------------------------------------------
def run_test(path, st):
    lab = R.label_from(path)
    print(f"\n=================== {lab} ===================")
    m, p, calib = base_model(path, st)

    base = results(m, p)
    base["Kalibrasi"] = calib
    print(f"  Kalibrasi: {calib}")
    for k, val in base.items():
        if isinstance(val, float):
            print(f"  {k:26s} {val:10.2f}")
    rows = [{"Test": lab, "Skenario": "Basis (kondisi test)", **base}]

    if "--viz" in sys.argv:
        try:
            m.fs.visualize(f"PLTU Pelabuhan Ratu Unit 1 - {lab}")
            input("\n  Visualisasi terbuka di browser. Tekan Enter untuk lanjut...")
        except Exception as ex:
            print("  Visualisasi gagal (coba: pip install idaes-ui):", ex)

    if SIM["WHATIF"]:
        print("\n  What-if pada daya sama:")
        for name, fn in scenarios(p):
            m2 = m.clone()
            fn(m2)
            try:
                solve(m2, name)
                r = results(m2, p)
                dthr = r["THR_kcal"] - base["THR_kcal"]
                dcoal = coal_delta(r["THR_kcal"], base["THR_kcal"], p)
                print(f"  - {name:28s} THR {r['THR_kcal']:8.1f} ({dthr:+6.1f} kcal/kWh)"
                      f"  batubara {dcoal:+6.2f} t/h")
                rows.append({"Test": lab, "Skenario": name, **r,
                             "dTHR_kcal": dthr, "dBatubara_tph": dcoal})
            except Exception as ex:
                print(f"  - {name}: gagal ({ex})")
    return rows


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    folder = args[0] if args else "."
    filt = args[1].lower() if len(args) > 1 else ""
    files = sorted(f for f in glob.glob(os.path.join(folder, "*.xlsm"))
                   if "performance" in os.path.basename(f).lower()
                   and filt in os.path.basename(f).lower()
                   and not os.path.basename(f).startswith("~$"))
    if not files:
        print("Tidak ada file PT yang cocok di", os.path.abspath(folder))
        return
    st = R.Steam()
    allrows = []
    for f in files:
        try:
            allrows += run_test(f, st)
        except Exception as ex:
            print("  GAGAL:", ex)
    if allrows:
        keys = []
        for r in allrows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        out = os.path.join(folder, "hasil_simulasi.csv")
        with open(out, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            for r in allrows:
                w.writerow({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})
        print("\nHasil tersimpan:", out)


if __name__ == "__main__":
    main()


# ============================================================================
# OFF-DESIGN: tekanan ekstraksi mengikuti flow (Stodola), input batubara -> beban
# ============================================================================
# data PT (gross MW, pemakaian sendiri MW, tekanan MS MPa a) untuk korelasi default
PT_POINTS = [(215.40, 16.37, 14.25), (258.57, 17.83, 14.87), (296.41, 17.07, 15.49),
             (331.48, 16.66, 14.84), (345.27, 17.02, 15.28)]


def _linfit(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return my - b * mx, b


def aux_power(pg_mw):
    a, b = _linfit([p[0] for p in PT_POINTS], [p[1] for p in PT_POINTS])
    return a + b * pg_mw


def ms_pressure_default(pg_mw):
    a, b = _linfit([p[0] for p in PT_POINTS], [p[2] for p in PT_POINTS])
    return a + b * pg_mw


STODOLA = ["hp2", "ip1", "ip2", "lp1", "lp2", "lp3", "lp4", "lp5"]


def enable_offdesign(m):
    """Ganti rasio tekanan tetap dengan hukum Stodola (P_inlet = K x flow), dikalibrasi
    dari solusi saat ini. Tekanan kondensor, CEP, dan selisih tekanan BFP-MS jadi input."""
    fs = m.fs
    if hasattr(fs, "c_stodola"):
        return
    v = pyo.value
    units = {n: getattr(fs, n) for n in STODOLA}
    fs.K_st = pyo.Param(STODOLA, mutable=True,
                        initialize={n: v(u.inlet.pressure[0]) / v(u.inlet.flow_mol[0])
                                    for n, u in units.items()})
    fs.c_stodola = pyo.Constraint(STODOLA, rule=lambda b, n: units[n].inlet.pressure[0] * 1e-5
                                  == fs.K_st[n] * units[n].inlet.flow_mol[0] * 1e-5)
    for n in ["hp1", "hp2", "ip1", "ip2", "lp1", "lp2", "lp3", "lp4", "lp5", "bfpt", "cep", "bfp"]:
        getattr(fs, n).ratioP[0].unfix()
    fs.P_cond = pyo.Param(initialize=v(fs.lp5.outlet.pressure[0]), mutable=True)
    fs.c_pcond = pyo.Constraint(expr=fs.lp5.outlet.pressure[0] * 1e-3 == fs.P_cond * 1e-3)
    fs.c_pbfpt = pyo.Constraint(expr=fs.bfpt.outlet.pressure[0] * 1e-3 == fs.P_cond * 1e-3)
    fs.P_cep = pyo.Param(initialize=v(fs.cep.outlet.pressure[0]), mutable=True)
    fs.c_pcep = pyo.Constraint(expr=fs.cep.outlet.pressure[0] * 1e-6 == fs.P_cep * 1e-6)
    fs.dP_fw = pyo.Param(initialize=v(fs.bfp.outlet.pressure[0]) - v(fs.sp0.inlet.pressure[0]),
                         mutable=True)
    fs.c_pbfp = pyo.Constraint(expr=fs.bfp.outlet.pressure[0] * 1e-6
                               == (fs.sp0.inlet.pressure[0] + fs.dP_fw) * 1e-6)
    fs.r_rh = pyo.Param(initialize=v(fs.rh.outlet.pressure[0]) / v(fs.rh.inlet.pressure[0]),
                        mutable=True)
    fs.rh.deltaP[0].unfix()
    fs.c_rhp = pyo.Constraint(expr=fs.rh.outlet.pressure[0] * 1e-6
                              == fs.r_rh * fs.rh.inlet.pressure[0] * 1e-6)


def _state(m, st):
    """Kondisi batas saat ini (untuk interpolasi bertahap)."""
    fs = m.fs
    v = pyo.value
    return dict(Q=v(fs.Q), P_ms=v(fs.sp0.inlet.pressure[0]) / 1e6,
                h_ms=v(fs.sp0.inlet.enth_mol[0]), T_hrh=v(fs.T_hrh) - 273.15,
                P_cond=v(fs.P_cond) / 1e6, F_sh=v(fs.F_sh), F_rh=v(fs.F_rh))


def _apply(m, s):
    fs = m.fs
    fs.Q_target.set_value(s["Q"])
    fs.sp0.inlet.pressure[0].fix(s["P_ms"] * 1e6)
    fs.sp0.inlet.enth_mol[0].fix(s["h_ms"])
    fs.T_hrh.set_value(s["T_hrh"] + 273.15)
    fs.P_cond.set_value(s["P_cond"] * 1e6)
    fs.F_sh.set_value(s["F_sh"])
    fs.F_rh.set_value(s["F_rh"])
    fs.mixrh.spray.flow_mol[0].fix(s["F_rh"])


def _predict_from_coal(m_base, p, st, inp, steps=4):
    """inp: coal_tph, coal (dict boiler_model), op (O2, TG, TA), opsional: P_ms (MPa a),
    T_ms, T_hrh (degC), P_cond (kPa a), sh_tph, rh_tph.
    Return (model, hasil dict). Beban dicari dari panas batubara (mode input batubara)."""
    import boiler_model as BM
    m = m_base.clone()
    m._solve_hist = []
    enable_offdesign(m)
    fs = m.fs
    fs.c_power.deactivate()
    fs.c_coal.activate()
    b = BM.boiler_efficiency(inp["coal"], inp["op"], inp["coal_tph"])
    Q_t = inp["coal_tph"] / 3.6 * inp["coal"]["GCV"] * KCAL * 1000 * b["eta"] / 100   # W
    s0 = _state(m, st)
    fs.Q_target.set_value(s0["Q"])
    # perkiraan beban untuk tekanan MS default
    pg_guess = pyo.value(fs.gen) / 1e6 * Q_t / s0["Q"]
    P_ms = inp.get("P_ms") or ms_pressure_default(pg_guess)
    T_ms = inp.get("T_ms") or p["T"]["ms"]
    s1 = dict(Q=Q_t, P_ms=P_ms, h_ms=jmol(st.h_pt(P_ms, T_ms)),
              T_hrh=inp.get("T_hrh") or s0["T_hrh"],
              P_cond=(inp["P_cond"] / 1000) if inp.get("P_cond") else s0["P_cond"],
              F_sh=mol(inp["sh_tph"] / 3.6) if inp.get("sh_tph") is not None else s0["F_sh"],
              F_rh=mol(max(inp["rh_tph"], 0.04) / 3.6) if inp.get("rh_tph") is not None else s0["F_rh"])
    solve(m, "off-design awal")
    for i in range(1, steps + 1):
        f = i / steps
        si = {k: s0[k] + f * (s1[k] - s0[k]) for k in s0}
        _apply(m, si)
        solve(m, f"off-design langkah {i}/{steps}")
    apply_heaters(m, inp.get("heaters"), steps)
    r = results(m, p)
    pg = r["Daya_MW"]
    aux = aux_power(pg)
    heat_in = inp["coal_tph"] * 1000 * inp["coal"]["GCV"]            # kcal/h
    r.update({
        "Coal_tph": inp["coal_tph"], "GCV": inp["coal"]["GCV"],
        "Eff_boiler_%": b["eta"], **{f"Rugi_{k}_%": x for k, x in b["losses"].items()},
        "Excess_air_%": b["excess_air"],
        "P_MS_MPa": P_ms, "Aux_MW": aux, "Daya_netto_MW": pg - aux,
        "GPHR_kcal": heat_in / (pg * 1000), "NPHR_kcal": heat_in / ((pg - aux) * 1000),
    })
    return m, r


def _predict_at_power(m_base, p, st, inp, pg_mw, steps=4):
    """Mode target beban: daya generator = pg_mw, kondisi siklus dari inp.
    Hasil: tekanan/suhu yang diprediksi + batubara yang DIBUTUHKAN (untuk cek feeder)."""
    import boiler_model as BM
    m = m_base.clone()
    m._solve_hist = []
    enable_offdesign(m)
    fs = m.fs
    fs.c_coal.deactivate()
    fs.c_power.activate()
    s0 = _state(m, st)
    s0["P"] = pyo.value(fs.gen)
    P_ms = inp.get("P_ms") or ms_pressure_default(pg_mw)
    T_ms = inp.get("T_ms") or p["T"]["ms"]
    s1 = dict(Q=s0["Q"], P=pg_mw * 1e6, P_ms=P_ms, h_ms=jmol(st.h_pt(P_ms, T_ms)),
              T_hrh=inp.get("T_hrh") or s0["T_hrh"],
              P_cond=(inp["P_cond"] / 1000) if inp.get("P_cond") else s0["P_cond"],
              F_sh=mol(inp["sh_tph"] / 3.6) if inp.get("sh_tph") is not None else s0["F_sh"],
              F_rh=mol(max(inp["rh_tph"], 0.04) / 3.6) if inp.get("rh_tph") is not None else s0["F_rh"])
    for i in range(1, steps + 1):
        f = i / steps
        si = {k: s0[k] + f * (s1[k] - s0[k]) for k in s0}
        _apply(m, si)
        fs.P_target.set_value(si["P"])
        solve(m, f"target beban langkah {i}/{steps}")
    apply_heaters(m, inp.get("heaters"), steps)
    r = results(m, p)
    v = pyo.value
    r.update({
        "P_EXT1_model_MPa": v(fs.hp1.outlet.pressure[0]) / 1e6,
        "P_CRH_model_MPa": v(fs.hp2.outlet.pressure[0]) / 1e6,
        "P_EXT3_model_MPa": v(fs.ip1.outlet.pressure[0]) / 1e6,
        "P_IPexh_model_MPa": v(fs.ip2.outlet.pressure[0]) / 1e6,
        "P_EXT5_model_MPa": v(fs.lp1.outlet.pressure[0]) / 1e6,
        "P_EXT6_model_MPa": v(fs.lp2.outlet.pressure[0]) / 1e6,
    })
    if inp.get("coal"):
        b = BM.boiler_efficiency(inp["coal"], inp["op"], inp.get("coal_tph"))
        r["Coal_dibutuhkan_tph"] = v(fs.Q) * 3600 / (KCAL * 1000) / (b["eta"] / 100 * inp["coal"]["GCV"]) / 1000
        r["Eff_boiler_%"] = b["eta"]
        r.update({f"Rugi_{k}_%": x for k, x in b["losses"].items()})
    return m, r


# ----------------------------------------------------------------------------
# STATUS FEEDWATER HEATER (out of service / degradasi TTD-DCA) UNTUK SIMULASI
# ----------------------------------------------------------------------------
EXT_SPLIT = dict(hph1="sp1", hph2="sp2", hph3="sp3", lph5="sp5", lph6="sp6", lph7="sp7", lph8="sp8")
OOS_FRAC = 1e-5     # fraksi ekstraksi sisa saat heater diisolasi (praktis nol, menjaga kestabilan numerik)


def apply_heaters(m, cfg, steps=4):
    """cfg: dict(oos=['hph1', ...], ttd={heater: degC}, dca={heater: degC}).
    Heater out of service dimodelkan: valve ekstraksi tertutup (aliran ekstraksi ~0) dan air
    feedwater/kondensat lewat bypass (duty sisi air = 0). Drain kaskade dari heater di atasnya
    tetap mengalir melewati shell ke heater berikutnya / DA / kondensor.
    Perubahan diterapkan bertahap (homotopi) agar solver tetap konvergen."""
    if not cfg:
        return
    fs = m.fs
    v = pyo.value
    oos = [n for n in cfg.get("oos", []) if n in EXT_SPLIT]
    ttd = {n: x for n, x in (cfg.get("ttd") or {}).items() if n in HEATERS and n not in oos and x is not None}
    dca = {n: x for n, x in (cfg.get("dca") or {}).items() if n in HEATERS and n not in oos and x is not None}
    if not (oos or ttd or dca):
        return
    # tahap 1: tutup valve ekstraksi bertahap + ubah TTD/DCA heater in service
    s0, sp = {}, {}
    for n in oos:
        fs.c_ttd[n].deactivate()
        sp[n] = getattr(fs, EXT_SPLIT[n]).split_fraction[0, "outlet_2"]
        s0[n] = v(sp[n])
        sp[n].fix(s0[n])
    t0 = {n: v(fs.TTD[n]) for n in ttd}
    d0 = {n: v(fs.DCA[n]) for n in dca}
    for i in range(1, steps + 1):
        f = i / steps
        for n in oos:
            sp[n].fix(s0[n] * (1 - f) + OOS_FRAC * f)
        for n, x in ttd.items():
            fs.TTD[n].set_value(t0[n] + f * (x - t0[n]))
        for n, x in dca.items():
            fs.DCA[n].set_value(d0[n] + f * (x - d0[n]))
        solve(m, f"status heater tahap 1 ({i}/{steps})")
    # tahap 2: air lewat bypass -> duty sisi air menuju nol
    if oos:
        q0 = {}
        for n in oos:
            fs.c_dca[n].deactivate()
            tq = getattr(fs, "t_" + n).heat_duty[0]
            q0[n] = v(tq)
            tq.fix(q0[n])
        for i in range(1, steps + 1):
            f = i / steps
            for n in oos:
                getattr(fs, "t_" + n).heat_duty[0].fix(q0[n] * (1 - f))
            solve(m, f"heater out of service tahap 2 ({i}/{steps})")
    m._heater_status = {n: "out of service" for n in oos}


def heater_status(m):
    return dict(getattr(m, "_heater_status", {}) or {})


def _retry(fn, *args, steps=(4, 8, 16)):
    last = None
    for n in steps:
        try:
            return fn(*args, steps=n)
        except Exception as ex:   # solver gagal -> ulang dengan langkah lebih kecil
            last = ex
    raise last


def predict_from_coal(m_base, p, st, inp):
    """Input batubara -> beban & NPHR (otomatis memperkecil langkah bila solver gagal)."""
    return _retry(_predict_from_coal, m_base, p, st, inp)


def predict_at_power(m_base, p, st, inp, pg_mw):
    """Target beban -> batubara dibutuhkan, tekanan ekstraksi (dengan pengulangan langkah)."""
    return _retry(_predict_at_power, m_base, p, st, inp, pg_mw)
