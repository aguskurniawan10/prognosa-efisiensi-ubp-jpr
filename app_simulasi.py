"""
PELITA · aplikasi SIMULASI (untuk Streamlit Community Cloud / server di luar jaringan pembangkit).

- Tidak terhubung ke PI / PI DataLink dan tidak menjalankan engine realtime.
- Model IDAES dikalibrasi dari file PT referensi (folder data/ repo privat, atau diunggah di aplikasi).
- Kondisi awal dari snapshot JSON yang diekspor dari dashboard server (opsional) atau template Excel.

Main file saat deploy:  app_simulasi.py
"""
import os
import runpy
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["PELITA_SIM_ONLY"] = "1"
if HERE not in sys.path:
    sys.path.insert(0, HERE)
os.chdir(HERE)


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

_status = siapkan_solver()
if _status != "ok":
    import streamlit as st
    st.error("Solver IPOPT / pustaka IDAES belum tersedia dan gagal diunduh otomatis. "
             "Cek log aplikasi (Manage app → logs).")
    st.code(_status[-3000:])
    st.stop()

runpy.run_path(os.path.join(HERE, "dashboard_realtime.py"), run_name="__main__")
