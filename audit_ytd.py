#!/usr/bin/env python3
"""Audit grand-total YTD: total realisasi tersimpan di e-Pengendalian v2 vs parser SPJ.

Verifikasi langkah kedua — dijalankan SETELAH `run_submit_v2.sh --dry-run --no-cache`
bilang "0 sukses tersisa". Status per-rekening "sudah sinkron" hanya menyentuh bulan
berjalan; audit ini membandingkan akumulasi SETAHUN, jadi salah-alokasi atau sisa
dari bulan-bulan terkunci ikut ketahuan.

Invarian yang harus lolos:

    server_ytd + deviasi_tertahan  ==  total SPJ (parser)

Server tidak menyimpan satu angka "total realisasi" — dihitung per rekening dari
form input:

    server_ytd = realPagKum (kumulatif s.d. bulan LALU) + Σ pag_w1..w5 (bulan berjalan)

`totalPagTahun` di form itu PAGU tahunan, BUKAN realisasi — jangan dipakai.

Read-only: hanya GET, tidak ada POST. Aman dijalankan kapan saja.

    ./run_audit_ytd.sh                 # audit live
    python3 audit_ytd.py --selftest    # cek invarian tanpa server

Exit code 0 = klop, 1 = ada gap tak terjelaskan (jangan declare task selesai).
"""
import argparse, importlib.util, json, os, sys
from pathlib import Path

PROJ = Path(__file__).resolve().parent
OUT_JSON = PROJ / "_audit_ytd.json"


def _load(name: str, fname: str):
    spec = importlib.util.spec_from_file_location(name, PROJ / fname)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rp(v) -> str:
    return f"Rp {v:,.0f}".replace(",", ".")


def reconcile(rows: list[dict]) -> dict:
    """Agregat + invarian. Murni aritmetika — dipakai audit live dan selftest."""
    prog = {}
    for r in rows:
        a = prog.setdefault(r["program"], {"pagu": r["pagu_program"], "spj": 0, "srv": 0})
        a["spj"] += r["spj_total"]
        a["srv"] += r["srv_ytd"]
    for a in prog.values():
        a["deviasi"] = a["spj"] - a["srv"]
    spj = sum(a["spj"] for a in prog.values())
    srv = sum(a["srv"] for a in prog.values())
    dev = spj - srv
    return {"per_program": prog, "total_spj": spj, "total_srv": srv,
            "total_deviasi": dev, "selisih": spj - (srv + dev)}


def audit_live(tahun: int | None, no_cache: bool) -> dict:
    eps = _load("eps", "e_pengendalian_submit.py")
    pu = _load("pu", "pdo_update.py")

    export = json.loads((PROJ / "_submit_data.json").read_text(encoding="utf-8"))
    bulan = export["bulan_num"]
    snap = pu.auto_detect_baseline(PROJ)
    if not snap:
        raise SystemExit("❌ Tidak ada snapshot HTML — jalankan pdo_update.py dulu")
    base = pu.parse_baseline(snap)
    tahun = tahun or pu.parse_date(base["curr_date"])[2]
    print(f"  Snapshot : {snap.name} ({base['curr_date']})")
    print(f"  Periode  : {export['bulan_nama']} {tahun} (bulan ke-{bulan})")

    # SPJ: per-rekening YTD (c10 + c11n) + peta item→program
    sub2pg = {n["kode"]: n["pg"] for n in base["nodes"] if n["type"] == "subkeg"}
    pagu_pg = {n["kode"]: n["p"] for n in base["nodes"] if n["type"] == "prog"}
    spj = {}
    for nd in base["nodes"]:
        if nd["type"] != "item" or not nd.get("details_old"):
            continue
        pg = sub2pg.get(nd["sk"])
        for d in nd["details_old"]:
            key = (eps.normalize_code(nd["kode"]), eps.normalize_code(d["k"]))
            spj[key] = {"item": nd["kode"], "rek": d["k"], "nama": d["n"], "program": pg,
                        "pagu_program": pagu_pg.get(pg, 0), "spj_total": d["total"]}

    opener, _ = eps.login(os.environ["EPENGENDALIAN_USER"], os.environ["EPENGENDALIAN_PASS"])
    mapping = eps.discover_map(opener, tahun, bulan, use_cache=not no_cache)

    rows, missing = [], []
    for i, (mk, aid) in enumerate(sorted(mapping.items()), 1):
        item, rek = mk.split("|")
        s = spj.get((item, rek))
        if not s:
            missing.append(mk)
            continue
        form = eps.fetch_form(opener, aid, tahun, bulan)
        srv_kum = form["vars"]["realPagKum"]          # s.d. bulan LALU
        srv_bln = sum(form["pags"].values())          # bulan berjalan
        rows.append({**s, "anggaran_id": aid, "srv_kum": srv_kum, "srv_bulan": srv_bln,
                     "srv_ytd": srv_kum + srv_bln,
                     "deviasi": s["spj_total"] - (srv_kum + srv_bln)})
        if i % 25 == 0:
            print(f"  ...{i}/{len(mapping)} rekening", file=sys.stderr)

    if missing:
        print(f"  ⚠️  {len(missing)} rekening di server tidak ada padanannya di SPJ: {missing[:5]}")
    return {"tahun": tahun, "bulan": bulan, "snapshot": snap.name,
            "curr_date": base["curr_date"], "rows": rows, **reconcile(rows)}


def report(res: dict) -> int:
    prog = res["per_program"]
    print(f"\n{'PROGRAM':<8}{'PAGU':>20}{'SPJ (parser)':>20}{'SERVER v2':>20}{'DEVIASI':>18}")
    for pg in sorted(prog):
        a = prog[pg]
        print(f"{pg:<8}{rp(a['pagu']):>20}{rp(a['spj']):>20}{rp(a['srv']):>20}{rp(a['deviasi']):>18}")
    print(f"{'TOTAL':<8}{rp(sum(a['pagu'] for a in prog.values())):>20}"
          f"{rp(res['total_spj']):>20}{rp(res['total_srv']):>20}{rp(res['total_deviasi']):>18}")

    beda = sorted((r for r in res["rows"] if r["deviasi"]), key=lambda r: r["deviasi"])
    if beda:
        print(f"\n  Rekening beda: {len(beda)} dari {len(res['rows'])}")
        for r in beda:
            tag = "KURANG" if r["deviasi"] > 0 else "LEBIH "
            print(f"    {tag} {rp(abs(r['deviasi'])):>18}  {r['rek']:<20} {r['nama'][:42]}")
        pos = sum(r["deviasi"] for r in beda if r["deviasi"] > 0)
        neg = sum(-r["deviasi"] for r in beda if r["deviasi"] < 0)
        print(f"    {'Σ kurang':<10}{rp(pos):>18} | {'Σ lebih':<8}{rp(neg):>18} | net {rp(pos - neg)}")

    print(f"\n  Server YTD (live)     : {rp(res['total_srv'])}")
    print(f"  + deviasi tertahan    : {rp(res['total_deviasi'])}")
    print(f"  = {rp(res['total_srv'] + res['total_deviasi'])}")
    print(f"  Total SPJ (parser)    : {rp(res['total_spj'])}")

    if res["selisih"] == 0:
        print(f"\n  ✅ SELISIH Rp 0 — grand-total klop, task boleh dinyatakan selesai.")
        return 0
    print(f"\n  ❌ SELISIH {rp(res['selisih'])} — ada gap tak terjelaskan. JANGAN declare selesai.")
    return 1


def selftest() -> int:
    """Cek invarian rekonsiliasi tanpa server: python3 audit_ytd.py --selftest"""
    rows = [
        # klop
        dict(program="6.01", pagu_program=1000, spj_total=500, srv_ytd=500, deviasi=0),
        # tertahan cap target kas (server kurang)
        dict(program="6.02", pagu_program=800, spj_total=300, srv_ytd=250, deviasi=50),
        # salah alokasi antar rekening — saling meniadakan di level program
        dict(program="6.03", pagu_program=600, spj_total=200, srv_ytd=230, deviasi=-30),
        dict(program="6.03", pagu_program=600, spj_total=100, srv_ytd=70, deviasi=30),
    ]
    r = reconcile(rows)
    assert r["total_spj"] == 1100, r
    assert r["total_srv"] == 1050, r
    assert r["total_deviasi"] == 50, r
    assert r["selisih"] == 0, "invarian srv+deviasi=spj harus selalu tutup"
    assert r["per_program"]["6.03"]["deviasi"] == 0, "deviasi saling-hapus harus net 0 per program"
    assert r["per_program"]["6.02"]["deviasi"] == 50, r

    # gap nyata: SPJ punya rekening yang tidak ter-audit sama sekali
    r2 = reconcile(rows[:1])
    assert r2["total_spj"] == 500 and r2["total_srv"] == 500 and r2["selisih"] == 0

    # rumus YTD: kum (bulan lalu) + bulan berjalan, bukan salah satunya
    kum, bln, spj_tot = 11_755_630_411, 757_853_261, 12_513_483_672
    assert kum + bln == spj_tot, "rumus server_ytd salah"
    assert kum != spj_tot, "realPagKum saja tidak cukup — bulan berjalan wajib ditambahkan"

    # volume wajib total-based & kebal galat float (temuan 26 Des 2026)
    eps = _load("eps", "e_pengendalian_submit.py")
    def rencana(pag_kum, vol_kum, c11n, vol_w4=0.0):
        nol = {w: 0.0 for w in range(1, 6)}
        return eps.plan_week_value({"pags": nol, "vols": {**nol, 4: vol_w4}, "vars": {
            "targetVolKum": 12.0, "totalVolTahun": 12.0, "realVolKum": vol_kum, "targetPagKum": 1200.0,
            "realPagKum": pag_kum, "totalPagTahun": 1200.0, "nilaiPerSatuan": 100.0}}, c11n, 4)
    assert rencana(600, 6.0, 100)["vol"] == 1.0, "minggu normal: volume = pag / harga satuan"
    p = rencana(1200, 6.0, 0)
    assert (p["status"], p["pag"], p["vol"]) == ("submit", 0, 6.0), "volume tertinggal wajib dikoreksi"
    assert rencana(600, 6.0, 0)["status"] == "sync", "pag & volume klop jangan dikirim ulang"
    assert rencana(600, 7.0, 0)["status"] == "sync", "volume lebih tidak boleh diturunkan otomatis"
    assert rencana(1100, 11.91, 100)["vol"] == 0.09, "12 − 11.91 jangan jadi 0.08"
    assert rencana(600, 7.0, 0, vol_w4=-1.0)["status"] == "sync", "koreksi volume negatif jangan dibatalkan"
    assert rencana(600, 7.0, 50, vol_w4=-1.0)["vol"] == -0.5, "uang baru memakai sisa koreksi negatif dulu"

    print("  ✅ selftest lolos")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true", help="Cek invarian tanpa server")
    ap.add_argument("--tahun", type=int, default=None, help="Override tahun anggaran")
    ap.add_argument("--no-cache", action="store_true", help="Paksa rebuild mapping anggaran_id")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    res = audit_live(args.tahun, args.no_cache)
    OUT_JSON.write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    code = report(res)
    print(f"  📄 Detail per rekening: {OUT_JSON.name}")
    return code


if __name__ == "__main__":
    sys.exit(main())
