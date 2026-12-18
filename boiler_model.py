"""
Model efisiensi boiler metode heat loss (indirect), mengikuti struktur sheet
"9.η Boiler Heat Loss" di file PT, dengan excess air dari O2 flue gas.

Input batubara (as received, %):
  - Ultimate: C, H, N, O, S, ASH, TM   (pakai bila tersedia), atau
  - Proximate: TM, ASH, VM, FC, S  -> ultimate dihitung dengan rumus Seyler
    (sama dengan sheet "Ultimate Analysis" file PT)
  - GCV as-fired (kcal/kg)
Input operasi: O2 flue gas keluar APH (%), suhu flue gas keluar APH (degC), suhu udara masuk (degC)
"""

import glob
import os
import warnings

BOILER_CFG = dict(
    CP_GAS=0.23,          # kcal/kg.K gas buang kering
    CP_VAP=0.45,          # kcal/kg.K uap air
    LATENT=584.0,         # kcal/kg
    HUMIDITY=0.0205,      # kg air/kg udara kering
    FLY_FRAC=0.90, FLY_GCV=450.0,      # fraksi & GCV fly ash (kcal/kg)
    BOT_FRAC=0.10, BOT_GCV=850.0,      # fraksi & GCV bottom ash
    RAD_REF=0.25,         # % radiasi & konveksi pada panas masuk referensi
    QIN_REF=218.0 * 4232, # t/h x kcal/kg (referensi ~ beban penuh)
    N_DAF=1.4,            # % nitrogen basis daf bila hanya proximate
    L_UNACC=0.53,         # % koreksi agar rata-rata sama dengan sheet PT (5 test: selisih -0.7..+1.4)
)


def ultimate_from_proximate(tm, ash, vm, fc, s, gcv, n_daf=None):
    """Seyler (Q dalam 100 kcal/kg daf, V % daf) -> C, H, N, O as received (%)."""
    n_daf = BOILER_CFG["N_DAF"] if n_daf is None else n_daf
    daf = 100.0 - tm - ash
    q = gcv / (daf / 100.0) / 100.0
    v = vm / (vm + fc) * 100.0
    c_daf = 0.59 * (q - 1.1 * v / 3.0) + 43.4
    h_daf = 0.069 * (q + v) - 2.86
    s_daf = s / daf * 100.0
    o_daf = 100.0 - c_daf - h_daf - n_daf - s_daf
    f = daf / 100.0
    return dict(C=c_daf * f, H=h_daf * f, N=n_daf * f, O=o_daf * f, S=s)


def boiler_efficiency(coal, op, coal_tph=None, cfg=None):
    """coal: dict %ar (C,H,N,O,S,ASH,TM) atau (TM,ASH,VM,FC,S) + GCV kcal/kg.
    op: O2 (%), TG (degC flue gas keluar APH), TA (degC udara masuk).
    Return dict rugi-rugi (%) dan efisiensi (%)."""
    k = dict(BOILER_CFG)
    if cfg:
        k.update(cfg)
    gcv = coal["GCV"]
    if not all(x in coal and coal[x] is not None for x in ("C", "H", "O")):
        coal = {**coal, **ultimate_from_proximate(coal["TM"], coal["ASH"], coal["VM"],
                                                   coal["FC"], coal.get("S", 0.3), gcv)}
    C, H, N, O, S = (coal[x] / 100 for x in ("C", "H", "N", "O", "S"))
    A, M = coal["ASH"] / 100, coal["TM"] / 100
    o2, tg, ta = op["O2"], op["TG"], op["TA"]
    dT = tg - ta

    ta_air = 11.6 * C + 34.8 * (H - O / 8) + 4.35 * S          # udara teoritis kg/kg
    ea = o2 / (21.0 - o2)
    aas = (1 + ea) * ta_air
    m_dfg = C * 44 / 12 + S * 2 + N + 0.77 * aas + 0.23 * (aas - ta_air)

    L = {}
    L["Dry gas"] = m_dfg * k["CP_GAS"] * dT / gcv * 100
    L["Hidrogen"] = 9 * H * (k["LATENT"] + k["CP_VAP"] * dT) / gcv * 100
    L["Moisture batubara"] = M * (k["LATENT"] + k["CP_VAP"] * dT) / gcv * 100
    L["Moisture udara"] = aas * k["HUMIDITY"] * k["CP_VAP"] * dT / gcv * 100
    L["Unburnt"] = A * (k["FLY_FRAC"] * k["FLY_GCV"] + k["BOT_FRAC"] * k["BOT_GCV"]) / gcv * 100
    qin = (coal_tph or 218.0) * gcv
    L["Radiasi"] = k["RAD_REF"] * k["QIN_REF"] / qin
    L["Tak terhitung"] = k["L_UNACC"]
    eta = 100 - sum(L.values())
    return dict(eta=eta, losses=L, excess_air=ea * 100, air_theory=ta_air, m_dfg=m_dfg,
                ultimate={x: coal[x] for x in ("C", "H", "N", "O", "S")})


# ----------------------------------------------------------------------------
def read_pt_boiler(path):
    """Ambil input boiler dari sheet '9.η Boiler Heat Loss' file PT."""
    import openpyxl
    warnings.filterwarnings("ignore")
    ws = openpyxl.load_workbook(path, data_only=True, read_only=True)["9.η Boiler Heat Loss"]
    v = {}
    for row in ws.iter_rows(min_row=1, max_row=60, values_only=True):
        cells = [c for c in row if c not in (None, "")]
        if len(cells) >= 2:
            nums = [c for c in cells[1:] if isinstance(c, (int, float))]
            if nums:
                v.setdefault(str(cells[0]).strip(), nums[0])
    coal = dict(C=v["Carbon"] * 100, H=v["Hydrogen"] * 100, N=v["Nitrogen"] * 100,
                O=v["Oxygen"] * 100, S=v["Sulphur"] * 100, ASH=v["Ash"] * 100,
                TM=v["Moisture"] * 100, GCV=v["Coal GCV"])
    op = dict(O2=v["%O2 in Flue Gas"], TG=v["Average Flue Gas Temperature"],
              TA=v["Ambient Temperature"])
    return coal, op, v.get("Boiler Efficiency"), v.get("Fuel firing rate", 0) / 1000


if __name__ == "__main__":
    import sys
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    rows = []
    for f in sorted(glob.glob(os.path.join(folder, "*.xlsm"))):
        if "performance" not in os.path.basename(f).lower():
            continue
        coal, op, eta_sheet, tph = read_pt_boiler(f)
        r = boiler_efficiency(coal, op, tph)
        rows.append((os.path.basename(f), r["eta"], eta_sheet * 100))
        print(f"{os.path.basename(f)[:45]:45s} model {r['eta']:6.2f}%  sheet {eta_sheet*100:6.2f}%  "
              f"selisih {r['eta']-eta_sheet*100:+5.2f}  EA {r['excess_air']:5.1f}%  "
              + " ".join(f"{k}:{x:.2f}" for k, x in r["losses"].items()))
    if rows:
        d = sum(a - b for _, a, b in rows) / len(rows)
        print(f"\nRata-rata selisih model - sheet: {d:+.2f} poin (koreksi L_UNACC saat ini "
              f"{BOILER_CFG['L_UNACC']:.2f}; nilai yang membuat rata-rata nol: {BOILER_CFG['L_UNACC'] + d:.2f})")
