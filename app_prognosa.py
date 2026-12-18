"""
PROGNOSA SFC & NPHR BULANAN (aplikasi berdiri sendiri)

Input per unit per bulan: hari operasi, beban gross rata-rata ATAU pola beban (jam per pita beban), GCV batubara,
harga, target RKAP dan faktor koreksi realisasi. Model IDAES (kalibrasi PT referensi) dijalankan pada PETA
PERFORMA (grid beban x GCV) sekali per unit, lalu tiap bulan dihitung dengan interpolasi -> cepat.

Tidak terhubung ke PI. Jalankan:  streamlit run app_prognosa.py   (deploy: main file = app_prognosa.py)
"""
import datetime as _dt
import io
import math
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
os.chdir(HERE)

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

import units_config as UC

st.set_page_config(page_title="Prognosa SFC & NPHR", layout="wide")

BG, PANEL, LINE, TXT, MUTED, HEAD = "#eef1f5", "#ffffff", "#d8dee6", "#16202c", "#5d6876", "#16233a"
CYAN, GREEN, AMBER, RED = "#1d6fd1", "#2e7d32", "#c98a00", "#c62828"
UCOL = {1: "#2f9e44", 2: "#1c7ed6", 3: "#9c36b5", 4: "#e8590c"}
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
PITA = [("Jam ≥300 MW", 330.0), ("Jam 250–300 MW", 275.0), ("Jam 200–250 MW", 225.0), ("Jam <200 MW", 190.0)]
MSP_DEF = [(180.0, 11.44), (270.0, 16.70), (400.0, 16.70)]
PLANT = getattr(UC, "PLANT_NAME", "PLTU")

st.markdown(f"""
<style>
 .stApp {{ background:{BG}; color:{TXT}; font-family:'Segoe UI',Arial,sans-serif; }}
 .block-container {{ padding-top:1.2rem; max-width:1500px; }}
 .head {{ background:{HEAD}; color:#fff; border-radius:8px; padding:12px 18px; margin-bottom:10px;
          display:flex; justify-content:space-between; align-items:center; }}
 .head .t {{ font-size:22px; font-weight:700; letter-spacing:.5px; }} .head .t span {{ color:#74c0fc; }}
 .head .s {{ font-size:12px; color:#c9d3e0; }}
 .ph {{ font-size:11px; font-weight:700; letter-spacing:.8px; text-transform:uppercase; color:{HEAD};
        border-left:3px solid {CYAN}; padding-left:8px; margin:10px 0 6px; }}
 .kpi {{ background:{PANEL}; border:1px solid {LINE}; border-radius:8px; padding:10px 14px; }}
 .kpi .l {{ font-size:11px; color:{MUTED}; text-transform:uppercase; letter-spacing:.6px; }}
 .kpi .v {{ font-size:24px; font-weight:700; color:{TXT}; }} .kpi .u {{ font-size:12px; color:{MUTED}; }}
 .kpi .d {{ font-size:11px; color:{MUTED}; }}
</style>""", unsafe_allow_html=True)


# ============================================================================ solver & login
def siapkan_solver():
    """Pastikan IPOPT & pustaka properti uap Helmholtz (IAPWS-95) IDAES tersedia.
    Di Streamlit Cloud (Debian) diunduh otomatis sekali: binari ubuntu2204 kompatibel dengan Debian."""
    import importlib
    import idaes  # noqa: F401  (menambahkan folder bin IDAES ke PATH)
    from idaes.config import get_data_directory
    data_dir, bin_dir, _ = get_data_directory()

    def ada():
        ext = ".dll" if os.name == "nt" else ".so"
        ipopt = os.path.join(bin_dir, "ipopt.exe" if os.name == "nt" else "ipopt")
        return (os.path.exists(os.path.join(bin_dir, "general_helmholtz_external" + ext))
                and (os.path.exists(ipopt) or shutil.which("ipopt")))

    def aktifkan():
        if bin_dir not in os.environ.get("PATH", ""):
            os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
        if os.name != "nt" and bin_dir not in os.environ.get("LD_LIBRARY_PATH", ""):
            os.environ["LD_LIBRARY_PATH"] = bin_dir + os.pathsep + os.environ.get("LD_LIBRARY_PATH", "")
        # modul Helmholtz mencari pustakanya saat di-import -> muat ulang bila sudah terlanjur di-import
        mod = sys.modules.get("idaes.models.properties.general_helmholtz.helmholtz_functions")
        if mod is not None and getattr(mod, "_flib", None) is None:
            importlib.reload(mod)
        from idaes.models.properties.general_helmholtz import helmholtz_available
        return helmholtz_available()

    if ada() and aktifkan():
        return "ok"
    exe = shutil.which("idaes") or os.path.join(os.path.dirname(sys.executable), "idaes")
    distro = []
    try:
        osr = open("/etc/os-release").read().lower()
        if "debian" in osr and "ubuntu" not in osr:      # Streamlit Cloud = Debian -> pakai binari ubuntu2204
            distro = [["--distro", "ubuntu2204"], []]
    except OSError:
        pass
    log = []
    for extra in (distro or [[], ["--distro", "ubuntu2204"]]):
        try:
            p = subprocess.run([exe, "get-extensions", *extra], capture_output=True, text=True, timeout=900)
            log.append(" ".join(extra) + "\n" + p.stdout[-600:] + p.stderr[-600:])
        except Exception as ex:
            log.append(str(ex))
        if ada():
            try:
                if aktifkan():
                    return "ok"
                log.append("pustaka Helmholtz ada tetapi gagal dimuat (cek packages.txt: libgfortran5, libgomp1)")
            except Exception as ex:
                log.append(f"gagal memuat pustaka: {ex}")
    return "\n".join(log)

def _users():
    out = {}
    try:
        u = st.secrets.get("users")
        if u:
            out.update({str(k): str(v) for k, v in dict(u).items()})
        if st.secrets.get("APP_PASSWORD"):
            out[str(st.secrets.get("APP_USER", "admin"))] = str(st.secrets.get("APP_PASSWORD"))
    except Exception:
        pass
    return out


def check_login():
    users = _users()
    if not users or st.session_state.get("login_user"):
        if st.session_state.get("login_user"):
            with st.sidebar:
                st.caption(f"Masuk sebagai **{st.session_state['login_user']}**")
                if st.button("Keluar"):
                    st.session_state.clear()
                    st.rerun()
        return True
    st.markdown('<div style="height:10vh"></div>', unsafe_allow_html=True)
    c = st.columns([1, 1.1, 1])[1]
    with c:
        st.markdown("### Prognosa SFC & NPHR")
        with st.form("login"):
            u = st.text_input("Username")
            p = st.text_input("Kata sandi", type="password")
            ok = st.form_submit_button("Masuk", type="primary", use_container_width=True)
        if ok:
            import hmac
            pw = users.get(str(u).strip())
            if pw is not None and hmac.compare_digest(str(p), pw):
                st.session_state["login_user"] = str(u).strip()
                st.rerun()
            st.error("Username atau kata sandi salah.")
    return False


if not check_login():
    st.stop()
_s = siapkan_solver()
if _s != "ok":
    st.error("Solver IPOPT / pustaka IDAES belum tersedia.")
    st.code(_s[-2000:])
    st.stop()


# ============================================================================ model
@st.cache_resource
def _lock():
    import threading
    return threading.Lock()


@st.cache_resource(show_spinner="Membangun model IDAES dari PT referensi (±1 menit, sekali saja)...")
def model(ref_pt, kal_ip=None, eta_ip=None, kal_lp=None, eta_lp=None):
    import rekonsiliasi_pt_idaes as R
    import simulasi_pltu_idaes as S
    stm = R.Steam()
    m0, p0, _ = S.base_model(ref_pt, stm, kal_ip=kal_ip, kal_lp=kal_lp, eta_ip=eta_ip, eta_lp=eta_lp)
    S.enable_offdesign(m0)
    return m0, p0, stm


NETMAX, COALMAX = {}, {}   # per sesi: DMN & batas coal per unit (panel ①)
AUX = {}      # unit -> (a, b): pemakaian sendiri = a + b * beban gross (MW); diisi dari panel ①


def aux_default():
    import simulasi_pltu_idaes as S
    a = S.aux_power(0.0)
    return round(a, 3), round(S.aux_power(100.0) - a, 5) / 100


def aux_power(g, unit=None):
    a, b = AUX.get(unit) or AUX.get(None) or aux_default()
    return a + b * g


def gross_for_net(net, unit=None):
    g = net + aux_power(net, unit)
    for _ in range(20):
        g = net + aux_power(g, unit)
    return g


def msp(g, curve):
    c = sorted(curve)
    return float(np.interp(g, [a for a, _ in c], [b for _, b in c]))


@st.cache_data(show_spinner=False, max_entries=2000)
def titik(unit, ref_pt, op_key, gross, gcv, g_full):
    """Satu titik peta performa (beban gross, GCV) -> coal, THR, η boiler. Hasil di-cache."""
    import simulasi_pltu_idaes as S
    uc = UC.UNITS[unit]
    op = dict(op_key)
    inp = dict(coal=dict(TM=op["TM"], ASH=op["ASH"], VM=op["VM"], FC=op["FC"], S=op["S"], GCV=float(gcv)),
               op=dict(O2=op["O2"], TG=op["TG"], TA=op["TA"]),
               P_ms=(round(op["P_ms"] * msp(gross, op["MSP"]) / msp(g_full, op["MSP"]), 3)
                     if op["SLIDE"] else op["P_ms"]),
               T_ms=op["T_ms"], T_hrh=op["T_hrh"], P_cond=op["P_cond"], rh_tph=op["rh_tph"], sh_tph=op["sh_tph"],
               coal_tph=225.0)
    with _lock():
        m0, p0, stm = model(ref_pt, uc.get("KAL_IP"), uc.get("ETA_IP"), uc.get("KAL_LP"), uc.get("ETA_LP"))
        _, r = S.predict_at_power(m0, p0, stm, inp, float(gross))
    return dict(gross=gross, gcv=gcv, coal=r["Coal_dibutuhkan_tph"], thr=r["THR_kcal"],
                eta=r["Eff_boiler_%"], ms=r.get("MS_tph"))


def peta(unit, ref_pt, op_key, loads, gcvs, g_full, prog=None):
    import simulasi_pltu_idaes as S
    if hasattr(S, "SOLVER_EXTRA"):
        S.SOLVER_EXTRA["max_cpu_time"] = 60          # titik yang tidak konvergen dilewati (diisi interpolasi)
    rows, n, k = [], len(loads) * len(gcvs), 0
    for g in loads:
        for c in gcvs:
            try:
                rows.append(titik(unit, ref_pt, op_key, round(float(g), 1), round(float(c), 0), round(g_full, 1)))
            except Exception as ex:
                rows.append(dict(gross=g, gcv=c, coal=np.nan, err=str(ex)[:80]))
            k += 1
            if prog:
                prog.progress(k / n, text=f"Unit {unit}: peta performa {k}/{n} titik")
    if hasattr(S, "SOLVER_EXTRA"):
        S.SOLVER_EXTRA.pop("max_cpu_time", None)
    df = pd.DataFrame(rows)
    df["net"] = df["gross"] - df["gross"].map(lambda g: aux_power(g, unit))
    df["nphr"] = df["coal"] * df["gcv"] / df["net"]
    return df


def interp2(df, key, g, c):
    """Interpolasi bilinear pada grid (beban gross x GCV); di luar grid dipotong ke tepi."""
    loads = np.sort(df["gross"].unique())
    gcvs = np.sort(df["gcv"].unique())
    tab = df.pivot_table(index="gross", columns="gcv", values=key).reindex(index=loads, columns=gcvs)
    tab = tab.interpolate(axis=0, limit_direction="both").interpolate(axis=1, limit_direction="both")
    g = min(max(g, loads[0]), loads[-1])
    c = min(max(c, gcvs[0]), gcvs[-1])
    by_g = [float(np.interp(c, gcvs, tab.loc[L].values)) if len(gcvs) > 1 else float(tab.loc[L].values[0])
            for L in loads]
    return float(np.interp(g, loads, by_g)) if len(loads) > 1 else by_g[0]


# ============================================================================ template input
KOLOM = (["Unit", "Bulan", "Hari operasi", "Beban gross rata-rata (MW)"] + [p for p, _ in PITA] +
         ["GCV (kcal/kg)", "Selisih COA→AR (kcal/kg)", "Harga batubara (Rp/kg)", "Target NPHR (kcal/kWh)",
          "Target SFC gross (kg/kWh)",
          "Koreksi realisasi (%)"])


def tabel_kosong(units, tahun):
    rows = []
    for u in units:
        for i, b in enumerate(BULAN):
            hari = pd.Period(f"{tahun}-{i + 1:02d}").days_in_month
            rows.append({"Unit": u, "Bulan": b, "Hari operasi": float(hari), "Beban gross rata-rata (MW)": 300.0,
                         **{p: np.nan for p, _ in PITA}, "GCV (kcal/kg)": 4300.0, "Selisih COA→AR (kcal/kg)": np.nan,
                         "Harga batubara (Rp/kg)": 1020.0,
                         "Target NPHR (kcal/kWh)": np.nan, "Target SFC gross (kg/kWh)": np.nan,
                         "Koreksi realisasi (%)": np.nan})
    return pd.DataFrame(rows, columns=KOLOM)


def template_bytes(df, tahun):
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Prognosa"
    ws["A1"] = f"Template input prognosa SFC & NPHR {tahun} · {PLANT}"
    ws["A1"].font = Font(name="Arial", bold=True, size=13, color="16233A")
    ws["A2"] = ("Isi sel kuning per unit per bulan. Beban: isi 'Beban gross rata-rata' ATAU jam per pita beban "
                "(bila jam pita diisi, pola beban yang dipakai). Hari operasi = hari sinkron (keluarkan hari outage). "
                "Koreksi realisasi (%) kosong = pakai faktor global di aplikasi.")
    ws["A2"].font = Font(name="Arial", italic=True, size=9, color="5D6876")
    thin = Side(style="thin", color="D0D7E1")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    for j, h in enumerate(KOLOM, 1):
        c = ws.cell(4, j, h)
        c.font = Font(name="Arial", bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="16233A")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[openpyxl.utils.get_column_letter(j)].width = 8 if j <= 2 else 14
    ws.row_dimensions[4].height = 45
    yel = PatternFill("solid", fgColor="FFF2CC")
    for i, row in enumerate(df[KOLOM].itertuples(index=False), 5):
        for j, v in enumerate(row, 1):
            c = ws.cell(i, j, None if (isinstance(v, float) and math.isnan(v)) else v)
            c.font = Font(name="Arial", size=10)
            c.border = box
            if j >= 3:
                c.fill = yel
                c.number_format = "0.00" if "SFC" in KOLOM[j - 1] else "#,##0.0"
    ws.freeze_panes = "C5"
    p = wb.create_sheet("Petunjuk")
    for r in [["Kolom", "Keterangan"],
              ["Hari operasi", "Jumlah hari unit sinkron dalam bulan tsb (outage/RSH dikeluarkan)."],
              ["Beban gross rata-rata", "Rata-rata beban gross saat sinkron (MW). Dipakai bila kolom jam pita kosong."],
              ["Jam per pita beban", "Opsional, lebih akurat: jam operasi di tiap pita. Beban wakil tiap pita: "
               + ", ".join(f"{p} = {m:.0f} MW" for p, m in PITA) + " (bisa diubah di aplikasi)."],
              ["GCV", "GCV batubara rencana (kcal/kg): as received, ATAU COA unloading (pilih basisnya di aplikasi)."],
              ["Selisih COA→AR", "Opsional, bila GCV = COA unloading: selisih ke as received (kcal/kg), rata-rata "
               "150–200. Kosong = nilai global di aplikasi."],
              ["Target NPHR / SFC", "Target RKAP (opsional) untuk pembanding."],
              ["Koreksi realisasi", "Tambahan % terhadap NPHR model steady (start-stop, transien, degradasi). "
               "Kalibrasi dari selisih realisasi vs model bulan-bulan sebelumnya."]]:
        p.append(r)
    p.column_dimensions["A"].width = 24
    p.column_dimensions["B"].width = 110
    for c in p[1]:
        c.font = Font(bold=True)
    for w_ in wb.worksheets:                      # siap cetak: landscape, muat 1 halaman lebar
        w_.page_setup.orientation = "landscape"
        w_.page_setup.paperSize = w_.PAPERSIZE_A4
        w_.sheet_properties.pageSetUpPr.fitToPage = True
        w_.page_setup.fitToWidth, w_.page_setup.fitToHeight = 1, 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def baca_template(data):
    raw = pd.read_excel(io.BytesIO(data), sheet_name=0, header=None)
    hr = next((i for i in range(min(len(raw), 20)) if str(raw.iat[i, 0]).strip().lower() == "unit"), None)
    if hr is None:
        raise ValueError("judul kolom 'Unit' tidak ditemukan — gunakan template dari aplikasi")
    df = pd.read_excel(io.BytesIO(data), sheet_name=0, header=hr)
    df.columns = [str(c).strip() for c in df.columns]
    df = df.rename(columns={"Target SFC netto (kg/kWh)": "Target SFC gross (kg/kWh)",
                            "GCV (kcal/kg)": "GCV (kcal/kg)"})
    miss = [c for c in ("Unit", "Bulan", "GCV (kcal/kg)") if c not in df.columns]
    if miss:
        raise ValueError(f"kolom wajib tidak ada: {', '.join(miss)}")
    for c in KOLOM:
        if c not in df.columns:
            df[c] = np.nan
    df = df[KOLOM].dropna(subset=["Unit", "Bulan"])
    df["Unit"] = df["Unit"].astype(int)
    df["Bulan"] = df["Bulan"].astype(str).str.strip().str[:3].str.capitalize().replace({"May": "Mei", "Aug": "Agu",
                                                                                         "Oct": "Okt", "Dec": "Des"})
    return df.reset_index(drop=True)


# ============================================================================ perhitungan
def gcv_ar(r, basis, d_global):
    """GCV as received (as fired) yang dipakai model. Bila input = COA unloading (as delivered), dikurangi selisih."""
    g = float(r["GCV (kcal/kg)"])
    if basis != "COA":
        return g, 0.0
    d = r.get("Selisih COA→AR (kcal/kg)")
    d = float(d) if d is not None and pd.notna(d) else d_global
    return g - d, d


def hitung(df, pmap, pita_mw, kor_global, coal_max, basis="AR", d_coa=175.0):
    """coal_max: dict unit -> batas coal (t/h). basis 'AR' = GCV as received, 'COA' = COA unloading."""
    out = []
    for _, r in df.iterrows():
        u = int(r["Unit"])
        if u not in pmap:
            continue
        pm = pmap[u]
        hari = float(r["Hari operasi"]) if pd.notna(r["Hari operasi"]) else 0.0
        gcv_in = float(r["GCV (kcal/kg)"])
        gcv, dcoa = gcv_ar(r, basis, d_coa)
        kor = float(r["Koreksi realisasi (%)"]) if pd.notna(r["Koreksi realisasi (%)"]) else kor_global
        jam_pita = [(float(r[p]) if pd.notna(r[p]) else 0.0, pita_mw[p]) for p, _ in PITA]
        if sum(j for j, _ in jam_pita) > 0:
            segs, mode = [(j, g) for j, g in jam_pita if j > 0], "pola beban"
        else:
            g = float(r["Beban gross rata-rata (MW)"]) if pd.notna(r["Beban gross rata-rata (MW)"]) else 0.0
            segs, mode = ([(hari * 24, g)] if g > 0 and hari > 0 else []), "rata-rata"
        e_g = e_n = coal_t = 0.0
        over = False
        for jam, g in segs:
            nphr = interp2(pm, "nphr", g, gcv) * (1 + kor / 100)
            net = g - aux_power(g, u)
            coal_tph = nphr * net / gcv                      # t/h (kcal/kWh * MW / kcal/kg)
            over |= coal_tph > coal_max.get(u, 225.0) + 1e-6
            e_g += g * jam
            e_n += net * jam
            coal_t += coal_tph * jam
        jam_tot = sum(j for j, _ in segs)
        harga = float(r["Harga batubara (Rp/kg)"]) if pd.notna(r["Harga batubara (Rp/kg)"]) else 0.0
        row = dict(Unit=u, Bulan=r["Bulan"], Mode=mode, Jam=jam_tot, GCV_input=gcv_in,
                   Basis="NK COA unloading" if basis == "COA" else "NK as received", Selisih_COA=dcoa, GCV=gcv, Koreksi=kor,
                   MW_rata=e_g / jam_tot if jam_tot else np.nan, MWh_gross=e_g, MWh_netto=e_n, Coal_ton=coal_t,
                   NPHR=coal_t * gcv / e_n if e_n else np.nan, GPHR=coal_t * gcv / e_g if e_g else np.nan,
                   SFC_gross=coal_t / e_g if e_g else np.nan, SFC_netto=coal_t / e_n if e_n else np.nan,
                   Biaya=coal_t * 1000 * harga, Rp_kWh=coal_t * 1000 * harga / (e_n * 1000) if e_n else np.nan,
                   Target_NPHR=r["Target NPHR (kcal/kWh)"], Target_SFC=r["Target SFC gross (kg/kWh)"],
                   Coal_lebih=over)
        out.append(row)
    return pd.DataFrame(out)


def agregat(res, by):
    g = res.groupby(by, sort=False)
    a = g.agg(MWh_gross=("MWh_gross", "sum"), MWh_netto=("MWh_netto", "sum"), Coal_ton=("Coal_ton", "sum"),
              Biaya=("Biaya", "sum"), Jam=("Jam", "sum")).reset_index()
    a["NPHR"] = (res.assign(_q=res["Coal_ton"] * res["GCV"]).groupby(by, sort=False)["_q"].sum().values
                 / a["MWh_netto"].replace(0, np.nan))
    a["SFC_gross"] = a["Coal_ton"] / a["MWh_gross"].replace(0, np.nan)
    a["SFC_netto"] = a["Coal_ton"] / a["MWh_netto"].replace(0, np.nan)
    a["Rp_kWh"] = a["Biaya"] / (a["MWh_netto"] * 1000).replace(0, np.nan)
    return a


def kpi(label, val, unit, d=""):
    return (f'<div class="kpi"><div class="l">{label}</div><div class="v">{val} <span class="u">{unit}</span></div>'
            f'<div class="d">{d}</div></div>')


def style(fig, h):
    fig.update_layout(height=h, paper_bgcolor=PANEL, plot_bgcolor=PANEL, font=dict(color=TXT, size=11),
                      margin=dict(l=50, r=20, t=50, b=40), hovermode="x unified",
                      legend=dict(orientation="h", y=1.12, x=0))
    fig.update_xaxes(showgrid=False, linecolor=LINE)
    fig.update_yaxes(gridcolor="#edf0f4", zeroline=False)
    return fig


# ============================================================================ export Excel
EXP_COLS = [  # (kolom hasil, judul, format)
    ("Unit", "Unit", "0"), ("Bulan", "Bulan", "@"), ("Mode", "Mode beban", "@"), ("Jam", "Jam operasi", "#,##0"),
    ("MW_rata", "Beban gross rata-rata (MW)", "#,##0.0"), ("Basis", "Input nilai kalor", "@"),
    ("GCV_input", "GCV input (kcal/kg)", "#,##0"), ("Selisih_COA", "Selisih COA→AR (kcal/kg)", "#,##0"),
    ("GCV", "NK as received dipakai (kcal/kg)", "#,##0"),
    ("Koreksi", "Koreksi realisasi (%)", "0.0"), ("MWh_gross", "Produksi gross (MWh)", "#,##0"),
    ("MWh_netto", "Produksi netto (MWh)", "#,##0"), ("Coal_ton", "Batubara (ton)", "#,##0"),
    ("NPHR", "NPHR (kcal/kWh)", "#,##0.0"), ("GPHR", "GPHR (kcal/kWh)", "#,##0.0"),
    ("SFC_gross", "SFC gross (kg/kWh)", "0.0000"), ("SFC_netto", "SFC netto (kg/kWh)", "0.0000"),
    ("Target_NPHR", "Target NPHR (kcal/kWh)", "#,##0.0"), ("Target_SFC", "Target SFC gross (kg/kWh)", "0.0000"),
    ("Biaya", "Biaya batubara (Rp)", "#,##0"), ("Rp_kWh", "Biaya (Rp/kWh netto)", "#,##0.0"),
    ("Coal_lebih", "Coal > batas mill", "@")]
AGG_COLS = [("MWh_gross", "Produksi gross (MWh)", "#,##0"), ("MWh_netto", "Produksi netto (MWh)", "#,##0"),
            ("Coal_ton", "Batubara (ton)", "#,##0"), ("Jam", "Jam operasi", "#,##0"),
            ("NPHR", "NPHR (kcal/kWh)", "#,##0.0"), ("SFC_gross", "SFC gross (kg/kWh)", "0.0000"),
            ("SFC_netto", "SFC netto (kg/kWh)", "0.0000"), ("Biaya", "Biaya batubara (Rp)", "#,##0"),
            ("Rp_kWh", "Biaya (Rp/kWh netto)", "#,##0.0")]


def export_xlsx(res, pmap, th, kg, info):
    """Workbook hasil prognosa yang rapi (format angka, judul, freeze pane, grafik)."""
    import openpyxl
    from openpyxl.chart import BarChart, LineChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    nav, grp = PatternFill("solid", fgColor="16233A"), PatternFill("solid", fgColor="DCE6F2")
    thin = Side(style="thin", color="D0D7E1")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    order = {b: i for i, b in enumerate(BULAN)}

    def judul(ws, t, sub):
        ws["A1"] = t
        ws["A1"].font = Font(name="Arial", bold=True, size=13, color="16233A")
        ws["A2"] = sub
        ws["A2"].font = Font(name="Arial", italic=True, size=9, color="5D6876")

    def tabel(ws, r0, cols, rows, widths=None):
        for j, (_, h, _f) in enumerate(cols, 1):
            c = ws.cell(r0, j, h)
            c.font = Font(name="Arial", bold=True, color="FFFFFF", size=10)
            c.fill = nav
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = box
            ws.column_dimensions[get_column_letter(j)].width = (widths or {}).get(j, max(11, min(22, len(h) * 0.9)))
        ws.row_dimensions[r0].height = 32
        for i, row in enumerate(rows, r0 + 1):
            for j, (k, _h, f) in enumerate(cols, 1):
                v = row.get(k)
                if isinstance(v, (float, np.floating)) and (math.isnan(v) or math.isinf(v)):
                    v = None
                elif isinstance(v, (np.integer,)):
                    v = int(v)
                elif isinstance(v, (np.floating,)):
                    v = float(v)
                elif isinstance(v, (bool, np.bool_)):
                    v = "YA" if v else ""
                c = ws.cell(i, j, v)
                c.number_format = f
                c.font = Font(name="Arial", size=10, bold=bool(row.get("_tebal")))
                c.border = box
                if row.get("_tebal"):
                    c.fill = grp
        return r0 + len(rows)

    plant = st.session_state.get("plant_nm", PLANT)
    sub = (f"{plant} · dibuat {_dt.datetime.now():%d-%m-%Y %H:%M} · model IDAES terkalibrasi PT · koreksi realisasi "
           f"global {kg:+.1f} %")
    # 1. Ringkasan
    ws = wb.active
    ws.title = "Ringkasan"
    judul(ws, f"Prognosa SFC & NPHR {th}", sub)
    tot = agregat(res.assign(Total="Pembangkit"), "Total").iloc[0].to_dict()
    pu = agregat(res, "Unit")
    rows = [dict(r, Nama=f"Unit {int(r['Unit'])}") for r in pu.to_dict("records")]
    rows.append(dict(tot, Nama="Pembangkit", _tebal=True))
    end = tabel(ws, 4, [("Nama", "Unit / pembangkit", "@")] + AGG_COLS, rows, {1: 16})
    r = end + 2
    ws.cell(r, 1, "Parameter asumsi").font = Font(name="Arial", bold=True, color="16233A")
    for k, v in info:
        r += 1
        ws.cell(r, 1, k).font = Font(name="Arial", size=10, color="5D6876")
        ws.cell(r, 2, v).font = Font(name="Arial", size=10)
    ws.column_dimensions["A"].width = 30
    ws.freeze_panes = "B5"
    # 2. Bulanan per unit
    w2 = wb.create_sheet("Prognosa bulanan")
    judul(w2, f"Prognosa bulanan per unit {th}", sub)
    rr = res.assign(_o=res["Bulan"].map(order)).sort_values(["Unit", "_o"]).to_dict("records")
    tabel(w2, 4, EXP_COLS, rr, {1: 6, 2: 7, 3: 11})
    w2.freeze_panes = "C5"
    w2.auto_filter.ref = f"A4:{get_column_letter(len(EXP_COLS))}{4 + len(rr)}"
    # 3. Pembangkit per bulan + grafik
    w3 = wb.create_sheet("Pembangkit per bulan")
    judul(w3, f"Pembangkit per bulan {th}", sub)
    pb = agregat(res, "Bulan")
    pb = pb.assign(_o=pb["Bulan"].map(order)).sort_values("_o")
    recs = pb.to_dict("records") + [dict(tot, Bulan="TOTAL", _tebal=True)]
    end = tabel(w3, 4, [("Bulan", "Bulan", "@")] + AGG_COLS, recs, {1: 9})
    n = len(pb)
    if n >= 2:
        jn = 1 + [k for k, _, _ in AGG_COLS].index("NPHR") + 1
        js = 1 + [k for k, _, _ in AGG_COLS].index("SFC_gross") + 1
        jc = 1 + [k for k, _, _ in AGG_COLS].index("Coal_ton") + 1
        cats = Reference(w3, min_col=1, min_row=5, max_row=4 + n)
        for col_, ttl, ytl, anchor in ((jn, "NPHR pembangkit (kcal/kWh)", "kcal/kWh", f"A{end + 3}"),
                                       (js, "SFC gross pembangkit (kg/kWh)", "kg/kWh", f"G{end + 3}")):
            ch = LineChart()
            ch.title, ch.y_axis.title, ch.height, ch.width = ttl, ytl, 7.5, 15
            ch.add_data(Reference(w3, min_col=col_, min_row=4, max_row=4 + n), titles_from_data=True)
            ch.set_categories(cats)
            for se in ch.series:
                se.smooth = False
                se.marker.symbol = "circle"
            ch.legend = None
            ch.x_axis.delete = False
            ch.y_axis.delete = False
            w3.add_chart(ch, anchor)
        bc = BarChart()
        bc.title, bc.y_axis.title, bc.height, bc.width = "Kebutuhan batubara (ton)", "ton", 7.5, 15
        bc.add_data(Reference(w3, min_col=jc, min_row=4, max_row=4 + n), titles_from_data=True)
        bc.set_categories(cats)
        bc.legend = None
        bc.x_axis.delete = False
        bc.y_axis.delete = False
        w3.add_chart(bc, f"A{end + 19}")
    w3.freeze_panes = "B5"
    # 4. Peta performa
    for u, pm in pmap.items():
        w4 = wb.create_sheet(f"Peta performa U{u}")
        judul(w4, f"Peta performa Unit {u} (model IDAES, kondisi steady, tanpa koreksi realisasi)", sub)
        cols = [("gross", "Beban gross (MW)", "#,##0.0"), ("net", "Beban netto (MW)", "#,##0.0"),
                ("gcv", "GCV (kcal/kg)", "#,##0"), ("coal", "Coal flow (t/h)", "#,##0.00"),
                ("nphr", "NPHR (kcal/kWh)", "#,##0.0"), ("thr", "THR siklus (kcal/kWh)", "#,##0.0"),
                ("eta", "Efisiensi boiler (%)", "0.00"), ("ms", "Main steam (t/h)", "#,##0.0")]
        tabel(w4, 4, cols, pm.to_dict("records"))
        w4.freeze_panes = "A5"
    for w_ in wb.worksheets:                      # siap cetak: landscape, muat 1 halaman lebar
        w_.page_setup.orientation = "landscape"
        w_.page_setup.paperSize = w_.PAPERSIZE_A4
        w_.sheet_properties.pageSetUpPr.fitToPage = True
        w_.page_setup.fitToWidth, w_.page_setup.fitToHeight = 1, 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ============================================================================ UI
st.markdown(f'<div class="head"><div><div class="t">Prognosa <span>SFC &amp; NPHR</span></div>'
            f'<div class="s">{st.session_state.get("plant_nm", PLANT)} · prognosa bulanan dari beban gross &amp; nilai kalor batubara · model IDAES '
            f'terkalibrasi PT</div></div><div class="s">{_dt.date.today():%d-%m-%Y}</div></div>',
            unsafe_allow_html=True)

units_all = list(UC.UNITS)
c0, c1, c2, c3 = st.columns([1.3, 1.1, 0.7, 1.9])
with c0:
    PLANT = st.text_input("Nama pembangkit", PLANT, key="plant_nm")
with c1:
    units = st.multiselect("Unit", units_all, default=units_all, format_func=lambda u: f"Unit {u}")
with c2:
    tahun = st.number_input("Tahun", 2024, 2040, _dt.date.today().year + (1 if _dt.date.today().month >= 10 else 0))
with c3:
    st.caption("Alur: ① cek file PT & parameter operasi → ② isi/unggah tabel input bulanan → ③ Hitung prognosa. "
               "Peta performa tiap unit dihitung sekali (± 3–8 menit), setelah itu perubahan input langsung dihitung.")
if not units:
    st.stop()

# ---- file PT
with st.expander("① File PT referensi & parameter operasi asumsi", expanded=False):
    ref = {}
    cols = st.columns(len(units))
    for col, u in zip(cols, units):
        with col:
            nm = UC.UNITS[u]["REF_PT"]
            cand = [nm, os.path.join(HERE, "data", os.path.basename(nm))]
            f = next((c for c in cand if os.path.exists(c)), None)
            k = f"pt_up_{u}"
            if st.session_state.get(k + "_path") and os.path.exists(st.session_state[k + "_path"]):
                f = st.session_state[k + "_path"]
            st.markdown(f"**Unit {u}** · " + (f"✅ {os.path.basename(f)}" if f else "— belum ada file PT"))
            up = st.file_uploader(f"Ganti/unggah PT Unit {u}", type=["xlsx", "xlsm"], key=k)
            if up is not None:
                import hashlib
                import tempfile
                h = hashlib.sha1(up.getvalue()).hexdigest()[:12]
                d = os.path.join(tempfile.gettempdir(), "pelita_pt")
                os.makedirs(d, exist_ok=True)
                p = os.path.join(d, f"U{u}_{h}{os.path.splitext(up.name)[1]}")
                if not os.path.exists(p):
                    open(p, "wb").write(up.getvalue())
                st.session_state[k + "_path"] = p
                f = p
            if f:
                ref[u] = f
            a0, b0 = aux_default()
            x1, x2 = st.columns(2)
            NETMAX[u] = x1.number_input(f"DMN U{u} (MW netto)", 50.0, 1500.0,
                                                  float(UC.UNITS[u].get("NET_MAX", 323.0)), 1.0, key=f"dmn_{u}")
            COALMAX[u] = x2.number_input(f"Batas coal U{u} (t/h)", 20.0, 1000.0,
                                                   float(UC.UNITS[u].get("COAL_MAX", 225.0)), 1.0, key=f"cmax_{u}")
            y1, y2 = st.columns(2)
            aa = y1.number_input(f"Aux U{u}: a (MW)", -50.0, 200.0, float(a0), 0.1, key=f"auxa_{u}",
                                 help="Pemakaian sendiri = a + b × beban gross. Default dari data PT.")
            bb = y2.number_input(f"Aux U{u}: b (MW/MW)", -0.2, 0.3, float(b0), 0.001, format="%.4f", key=f"auxb_{u}")
            AUX[u] = (aa, bb)
    st.markdown('<div class="ph">Parameter operasi asumsi (berlaku untuk semua bulan)</div>', unsafe_allow_html=True)
    a = st.columns(6)
    OP = {}
    defs = [("T_ms", "Suhu main steam (°C)", 538.0), ("T_hrh", "Suhu hot reheat (°C)", 538.0),
            ("P_cond", "Back pressure (kPa a)", 7.9), ("rh_tph", "Spray RH (t/h)", 40.0),
            ("sh_tph", "Spray SH (t/h)", 65.0), ("O2", "O2 keluar APH (%)", 3.0), ("TG", "Flue gas keluar APH (°C)", 150.0),
            ("TA", "Suhu udara masuk (°C)", 30.0), ("TM", "Total moisture (% ar)", 32.5), ("ASH", "Ash (% ar)", 5.5),
            ("VM", "Volatile matter (% ar)", 35.2), ("FC", "Fixed carbon (% ar)", 26.8), ("S", "Sulfur (% ar)", 0.2),
            ("P_ms", "Tekanan MS beban penuh (MPa a)", 14.8)]
    for i, (k, lab, v) in enumerate(defs):
        with a[i % 6]:
            OP[k] = st.number_input(lab, value=float(v), key=f"op_{k}", format="%.2f")
    OP["SLIDE"] = st.checkbox("Tekanan main steam mengikuti kurva sliding pressure (nilai di atas = tekanan pada "
                              "beban penuh, diskalakan ke tiap beban)", value=True)
    msp_df = st.data_editor(pd.DataFrame(MSP_DEF, columns=["Beban gross (MW)", "Tekanan MS (MPa a)"]),
                            key="msp_ed", num_rows="dynamic", hide_index=True,
                            column_config={"Beban gross (MW)": st.column_config.NumberColumn(format="%.1f"),
                                           "Tekanan MS (MPa a)": st.column_config.NumberColumn(format="%.2f")})
    _m = msp_df.dropna()
    OP["MSP"] = tuple((float(a_), float(b_)) for a_, b_ in _m.itertuples(index=False)) if len(_m) >= 2 else tuple(MSP_DEF)
    st.caption("Kurva sliding pressure (dipakai sebagai bentuk/rasio): tekanan pada tiap beban = tekanan beban penuh × "
               "kurva(beban) / kurva(beban penuh).")
    st.caption("Proximate (TM, ash, VM, FC) dipakai untuk menghitung efisiensi boiler; GCV diambil per bulan dari "
               "tabel input. Isi sesuai rata-rata batubara rencana. Spray & O2 dianggap tetap pada semua beban.")
    st.markdown('<div class="ph">Pita beban & faktor koreksi</div>', unsafe_allow_html=True)
    b = st.columns(6)
    pita_mw = {}
    for i, (p, m) in enumerate(PITA):
        with b[i]:
            pita_mw[p] = st.number_input(f"Beban wakil {p.replace('Jam ', '')}", value=m, key=f"pita_{i}")
    with b[4]:
        kor_global = st.number_input("Koreksi realisasi global (%)", -5.0, 15.0, 1.5, 0.1,
                                     help="Tambahan terhadap NPHR model steady: start-stop, transien, degradasi.")
    with b[5]:
        nlv = st.selectbox("Resolusi peta", ["Cepat (5 beban × 3 GCV)", "Teliti (7 beban × 4 GCV)"])
missing = [u for u in units if u not in ref]
if missing:
    st.warning("Belum ada file PT untuk " + ", ".join(f"Unit {u}" for u in missing) +
               " — unggah di panel ① atau taruh di folder data/.")
units_ok = [u for u in units if u in ref]

# ---- tabel input
st.markdown('<div class="ph">② Input bulanan</div>', unsafe_allow_html=True)
g1, g2, g3 = st.columns([1.4, 0.9, 2.2])
with g1:
    basis_gcv = st.radio("Pilihan input nilai kalor (NK)", ["AR", "COA"], horizontal=True, key="basis_gcv",
                         format_func=lambda x: "NK as received" if x == "AR" else "NK COA unloading")
with g2:
    d_coa = st.number_input("Selisih NK COA → as received (kcal/kg)", 0.0, 600.0, 175.0, 5.0, key="d_coa",
                            disabled=basis_gcv != "COA",
                            help="GCV as received = GCV COA unloading − selisih. Rata-rata 150–200 kcal/kg (moisture "
                                 "naik selama penimbunan/handling). Bisa diisi per bulan di kolom tabel.")
with g3:
    st.caption("Kolom 'GCV (kcal/kg)' diisi sesuai pilihan. Bila **NK COA unloading**, model memakai NK as received = "
               "NK COA − selisih (global, atau kolom 'Selisih COA→AR' per bulan bila diisi). Konsumsi batubara & SFC "
               "dihitung pada basis as received (batubara yang dibakar).")
key_df = f"prog_df_{tahun}"
if key_df not in st.session_state:
    st.session_state[key_df] = tabel_kosong(units_all, tahun)
l1, l2, l3 = st.columns([1.2, 1, 1])
with l1:
    upf = st.file_uploader("Unggah template input (.xlsx)", type=["xlsx", "xlsm"], key="prog_up")
    if upf is not None and st.session_state.get("prog_up_id") != (upf.name, upf.size):
        try:
            st.session_state[key_df] = baca_template(upf.getvalue())
            st.session_state["prog_up_id"] = (upf.name, upf.size)
            st.session_state["prog_ver"] = st.session_state.get("prog_ver", 0) + 1
            st.rerun()
        except Exception as ex:
            st.error(f"File tidak bisa dibaca: {ex}")
with l2:
    st.download_button("⬇ Unduh template (isi tabel saat ini)", template_bytes(st.session_state[key_df], tahun),
                       file_name=f"Template_Prognosa_{tahun}.xlsx", use_container_width=True)
with l3:
    if st.button("↺ Kosongkan / reset tabel", use_container_width=True):
        st.session_state[key_df] = tabel_kosong(units_all, tahun)
        st.session_state["prog_ver"] = st.session_state.get("prog_ver", 0) + 1
        st.rerun()
df_in = st.session_state[key_df]
ed = st.data_editor(df_in[df_in["Unit"].isin(units)], key=f"prog_ed_{st.session_state.get('prog_ver', 0)}",
                    hide_index=True, use_container_width=True, height=min(38 * (12 * len(units) + 1), 520),
                    disabled=["Unit", "Bulan"],
                    column_config={c: st.column_config.NumberColumn(c, format="%.2f" if "SFC" in c else "%.1f")
                                   for c in KOLOM[2:]})
st.caption("Isi 'Beban gross rata-rata' ATAU jam per pita beban (lebih akurat bila pola beban bervariasi). "
           "Hari operasi = hari sinkron; isi 0 untuk bulan overhaul.")

go_btn = st.button("③ Hitung prognosa", type="primary", use_container_width=True, disabled=not units_ok)
op_key = tuple(sorted(OP.items()))
if go_btn:
    df_all = st.session_state[key_df].set_index(["Unit", "Bulan"])
    df_all.update(ed.set_index(["Unit", "Bulan"]))
    st.session_state[key_df] = df_all.reset_index()[KOLOM]
    d = ed[ed["Unit"].isin(units_ok)]
    nl, nc = (5, 3) if nlv.startswith("Cepat") else (7, 4)
    pmap = {}
    prog = st.progress(0.0, text="Menyiapkan peta performa...")
    try:
        for u in units_ok:
            du = d[d["Unit"] == u]
            g_full = gross_for_net(NETMAX.get(u, UC.UNITS[u].get("NET_MAX", 323.0)), u)
            gmax = g_full + 5
            used = list(du["Beban gross rata-rata (MW)"].dropna()) + [pita_mw[p] for p, _ in PITA
                                                                      if du[p].fillna(0).sum() > 0]
            gmin = max(0.55 * g_full, min(used + [0.6 * g_full]) - 5)
            loads = np.linspace(gmin, max(gmax, max(used + [gmin + 50]) + 5), nl)
            gv = pd.Series([gcv_ar(r_, basis_gcv, d_coa)[0] for _, r_ in du.iterrows()
                            if pd.notna(r_["GCV (kcal/kg)"])], dtype=float)
            lo, hi = (float(gv.min()), float(gv.max())) if len(gv) else (4200.0, 4400.0)
            if hi - lo < 200:
                lo, hi = lo - 100, hi + 100
            gcvs = np.linspace(lo - 50, hi + 50, nc)
            pmap[u] = peta(u, ref[u], op_key, [round(x, 1) for x in loads], [round(x, -1) for x in gcvs], g_full, prog)
        prog.empty()
        res = hitung(d, pmap, pita_mw, kor_global,
                     {u: COALMAX.get(u, UC.UNITS[u].get("COAL_MAX", 225.0)) for u in units_ok}, basis_gcv, d_coa)
        info = ([("Unit dihitung", ", ".join(f"Unit {u}" for u in units_ok)),
                 ("Resolusi peta performa", nlv), ("Koreksi realisasi global (%)", kor_global),
                 ("Tekanan MS", "sliding pressure" if OP["SLIDE"] else "tetap"),
                 ("Input nilai kalor", "NK COA unloading" if basis_gcv == "COA" else "NK as received"),
                 ("Selisih COA→AR global (kcal/kg)", d_coa if basis_gcv == "COA" else "-")]
                + [(lab, OP[k]) for k, lab, _ in defs]
                + [(f"Beban wakil {p}", pita_mw[p]) for p, _ in PITA]
                + [(f"Unit {u}: DMN (MW) / batas coal (t/h) / aux a + b·gross",
                    f"{NETMAX.get(u, 0):.0f} / {COALMAX.get(u, 0):.0f} / {AUX.get(u, aux_default())[0]:.2f} + "
                    f"{AUX.get(u, aux_default())[1]:.4f}·gross") for u in units_ok]
                + [(f"Unit {u}: file PT", os.path.basename(ref[u])) for u in units_ok])
        st.session_state["prog_res"] = (res, pmap, tahun, kor_global, info)
    except Exception as ex:
        prog.empty()
        st.error(f"Perhitungan gagal: {ex}")

# ============================================================================ hasil
pr = st.session_state.get("prog_res")
if pr:
    res, pmap, th, kg = pr[:4]
    info = pr[4] if len(pr) > 4 else []
    res = res[res["Jam"] > 0]
    if res.empty:
        st.info("Tidak ada bulan dengan jam operasi > 0.")
        st.stop()
    st.markdown(f'<div class="ph">Hasil prognosa {th}</div>', unsafe_allow_html=True)
    tot = agregat(res.assign(Total="Pembangkit"), "Total").iloc[0]
    k = st.columns(6)
    k[0].markdown(kpi("NPHR tahunan", f"{tot['NPHR']:,.0f}", "kcal/kWh", "tertimbang energi netto"),
                  unsafe_allow_html=True)
    k[1].markdown(kpi("SFC gross", f"{tot['SFC_gross']:.4f}", "kg/kWh", f"netto {tot['SFC_netto']:.4f}"),
                  unsafe_allow_html=True)
    k[2].markdown(kpi("Produksi netto", f"{tot['MWh_netto'] / 1e3:,.1f}", "GWh", f"gross {tot['MWh_gross'] / 1e3:,.1f} GWh"),
                  unsafe_allow_html=True)
    k[3].markdown(kpi("Kebutuhan batubara", f"{tot['Coal_ton'] / 1e3:,.1f}", "ribu ton",
                      f"{tot['Coal_ton'] / 12 / 1e3:,.1f} ribu ton/bulan rata-rata"), unsafe_allow_html=True)
    k[4].markdown(kpi("Biaya batubara", f"{tot['Biaya'] / 1e9:,.1f}", "miliar Rp", f"{tot['Rp_kWh']:,.0f} Rp/kWh netto"),
                  unsafe_allow_html=True)
    k[5].markdown(kpi("Koreksi realisasi", f"{kg:+.1f}", "%", "global (kolom per bulan bila diisi)"),
                  unsafe_allow_html=True)
    xls = export_xlsx(res, pmap, th, kg, info)
    e1, e2 = st.columns([1, 3])
    e1.download_button("⬇ Export hasil ke Excel", xls, file_name=f"Hasil_Prognosa_SFC_NPHR_{th}.xlsx",
                       type="primary", use_container_width=True)
    e2.caption("Isi file: Ringkasan (per unit & pembangkit + parameter asumsi), Prognosa bulanan per unit, "
               "Pembangkit per bulan (dengan grafik NPHR, SFC, batubara), dan Peta performa tiap unit.")
    if res["Coal_lebih"].any():
        b = res[res["Coal_lebih"]]
        st.warning("Coal flow melebihi batas mill pada: " + ", ".join(f"U{r.Unit} {r.Bulan}" for r in b.itertuples())
                   + " — beban tsb kemungkinan tidak tercapai dengan GCV rencana.")

    order = {b: i for i, b in enumerate(BULAN)}
    t1, t2, t3, t4 = st.tabs(["Tren bulanan", "Per unit", "Tabel hasil", "Peta performa"])
    with t1:
        pb = agregat(res, "Bulan")
        pb = pb.sort_values("Bulan", key=lambda s: s.map(order))
        fig = make_subplots(rows=1, cols=2, subplot_titles=("NPHR (kcal/kWh)", "SFC gross (kg/kWh)"),
                            horizontal_spacing=0.08)
        for u in sorted(res["Unit"].unique()):
            ru = res[res["Unit"] == u].sort_values("Bulan", key=lambda s: s.map(order))
            col = UCOL.get(u, CYAN)
            for j, (kk, tk) in enumerate((("NPHR", "Target_NPHR"), ("SFC_gross", "Target_SFC")), 1):
                fig.add_trace(go.Scatter(x=ru["Bulan"], y=ru[kk], name=f"Unit {u}", legendgroup=f"u{u}",
                                         showlegend=j == 1, mode="lines+markers", line=dict(color=col, width=2)),
                              row=1, col=j)
                if ru[tk].notna().any():
                    fig.add_trace(go.Scatter(x=ru["Bulan"], y=ru[tk], name=f"Target U{u}", legendgroup=f"t{u}",
                                             showlegend=j == 1, mode="lines", line=dict(color=col, width=1.4, dash="dot")),
                                  row=1, col=j)
        for j, kk in enumerate(("NPHR", "SFC_gross"), 1):
            fig.add_trace(go.Scatter(x=pb["Bulan"], y=pb[kk], name="Pembangkit", legendgroup="pl", showlegend=j == 1,
                                     mode="lines+markers", line=dict(color=HEAD, width=3)), row=1, col=j)
        style(fig, 400)
        for a_ in fig.layout.annotations:
            a_.font = dict(size=12, color=TXT)
        st.plotly_chart(fig, use_container_width=True)
        fig2 = go.Figure()
        for u in sorted(res["Unit"].unique()):
            ru = res[res["Unit"] == u].sort_values("Bulan", key=lambda s: s.map(order))
            fig2.add_trace(go.Bar(x=ru["Bulan"], y=ru["Coal_ton"] / 1e3, name=f"Unit {u}", marker_color=UCOL.get(u, CYAN)))
        style(fig2, 320)
        fig2.update_layout(barmode="stack", title=dict(text="Kebutuhan batubara (ribu ton/bulan)", font=dict(size=12)),
                           yaxis_title="ribu ton")
        st.plotly_chart(fig2, use_container_width=True)
    with t2:
        pu = agregat(res, "Unit")
        st.dataframe(pu.rename(columns={"MWh_gross": "MWh gross", "MWh_netto": "MWh netto", "Coal_ton": "Batubara (ton)",
                                        "Biaya": "Biaya (Rp)", "SFC_gross": "SFC gross", "SFC_netto": "SFC netto",
                                        "Rp_kWh": "Rp/kWh netto"})
                     .style.format({"MWh gross": "{:,.0f}", "MWh netto": "{:,.0f}", "Batubara (ton)": "{:,.0f}",
                                    "Biaya (Rp)": "{:,.0f}", "Jam": "{:,.0f}", "NPHR": "{:,.1f}",
                                    "SFC gross": "{:.4f}", "SFC netto": "{:.4f}", "Rp/kWh netto": "{:,.1f}"}),
                     use_container_width=True, hide_index=True)
    with t3:
        show = res.rename(columns={"MW_rata": "Beban gross rata-rata (MW)", "MWh_gross": "MWh gross",
                                   "MWh_netto": "MWh netto", "Coal_ton": "Batubara (ton)", "SFC_gross": "SFC gross",
                                   "SFC_netto": "SFC netto", "Biaya": "Biaya (Rp)", "Rp_kWh": "Rp/kWh netto",
                                   "Koreksi": "Koreksi (%)", "Target_NPHR": "Target NPHR", "Target_SFC": "Target SFC gross",
                                   "Coal_lebih": "Coal > batas"})
        st.dataframe(show.style.format({c: "{:,.1f}" for c in show.columns if show[c].dtype.kind == "f"} |
                                       {"SFC gross": "{:.4f}", "SFC netto": "{:.4f}", "Target SFC gross": "{:.4f}",
                                        "Biaya (Rp)": "{:,.0f}", "MWh gross": "{:,.0f}", "MWh netto": "{:,.0f}",
                                        "Batubara (ton)": "{:,.0f}"}, na_rep="-"),
                     use_container_width=True, hide_index=True, height=420)
        st.download_button("⬇ Export hasil ke Excel", xls, file_name=f"Hasil_Prognosa_SFC_NPHR_{th}.xlsx",
                           key="dl_tab")
    with t4:
        uu = st.selectbox("Unit", list(pmap), format_func=lambda u: f"Unit {u}", key="peta_u")
        pm = pmap[uu].dropna(subset=["nphr"])
        fig3 = go.Figure()
        for i, (c, d_) in enumerate(pm.groupby("gcv")):
            fig3.add_trace(go.Scatter(x=d_["net"], y=d_["nphr"], name=f"GCV {c:,.0f}", mode="lines+markers"))
        style(fig3, 380)
        fig3.update_layout(title=dict(text=f"Peta performa Unit {uu}: NPHR model (tanpa koreksi) vs beban netto",
                                      font=dict(size=12)), xaxis_title="Beban netto (MW)", yaxis_title="NPHR (kcal/kWh)")
        st.plotly_chart(fig3, use_container_width=True)
        st.caption("Titik hasil model IDAES (kondisi steady, parameter operasi asumsi). Nilai bulanan diinterpolasi "
                   "bilinear dari grid ini; di luar rentang grid dipotong ke tepi.")
