#!/usr/bin/env python3
"""Builds db.json for Thali from public food composition databases.

Sources (all free and public):
  - USDA FoodData Central: SR Legacy (~7,800 foods), Foundation Foods, FNDDS survey foods (~5,000 dishes as eaten)
  - IFCT 2017 (National Institute of Nutrition, India), via the open @ifct2017/compositions package

Runs on GitHub Actions (see build-foods.yml). No extra packages needed.
To test with files already on disk: LOCAL_DIR=/path python3 tools/build_foods.py
"""
import csv, io, json, os, re, statistics, sys, urllib.request, zipfile

_HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("OUT") or os.path.join(os.path.dirname(_HERE) if os.path.basename(_HERE) == "tools" else os.getcwd(), "db.json")
LOCAL = os.environ.get("LOCAL_DIR")

USDA = [
    ("SR", ["https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_json_2018-04.zip"]),
    ("FND", ["https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2026-10-29.zip",
             "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2026-04-30.zip",
             "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2025-12-18.zip"]),
    ("FNDDS", ["https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_survey_food_json_2024-10-31.zip"]),
]
IFCT_URLS = [
    "https://unpkg.com/@ifct2017/compositions@2.0.9/index.csv",
    "https://cdn.jsdelivr.net/npm/@ifct2017/compositions@2.0.9/index.csv",
    "https://raw.githubusercontent.com/ifct2017/compositions/master/index.csv",
]

# Our columns and their target units
COLS = ["kcal","protein_g","carbs_g","fat_g","fiber_g","sugar_g","sodium_mg","potassium_mg","calcium_mg","iron_mg",
        "magnesium_mg","zinc_mg","vitA_mcg","vitC_mg","vitD_mcg","vitE_mg","vitK_mcg","b12_mcg","folate_mcg","omega3_g","satfat_g","epadha_g","addsug_g"]
TARGET_UNIT = {c: c.rsplit("_", 1)[1] if "_" in c else "kcal" for c in COLS}

# USDA nutrient numbers, in order of preference
NUM = {
    "kcal": ["208", "958", "957"],
    "protein_g": ["203"], "carbs_g": ["205", "205.2"], "fat_g": ["204", "298"],
    "fiber_g": ["291"], "sugar_g": ["269", "269.3"], "sodium_mg": ["307"], "potassium_mg": ["306"],
    "calcium_mg": ["301"], "iron_mg": ["303"], "magnesium_mg": ["304"], "zinc_mg": ["309"],
    "vitA_mcg": ["320"], "vitC_mg": ["401"], "vitD_mcg": ["328"], "vitE_mg": ["323"], "vitK_mcg": ["430"],
    "b12_mcg": ["418"], "folate_mcg": ["435", "417", "432"],
    "satfat_g": ["606"],
}
OMEGA3 = {"ala": ["851", "619"], "epadha": ["629", "621"]}  # omega3_g = ALA (or total 18:3); epadha_g = EPA + DHA

# Added sugar isn't recorded for most foods, so it is estimated from the food's name and composition
# (the app labels it as an estimate). Milk sugar (tracks calcium) and sugar held in fibre (whole fruit) are not counted.
SWEETS = re.compile(r"sugar|syrup|honey|candy|candies|soda|cola|soft drink|sweetened|cookie|cake|pie\b|pastry|pastries|donut|doughnut|ice cream|frozen dessert|chocolate|jam\b|jelly|marmalade|dessert|pudding|frosting|icing|sweet\b|sweets|cereal|granola|muffin|brownie|wafer|toffee|fudge|marshmallow|sherbet|sorbet|energy drink|sports drink|fruit drink|fruit punch|lemonade|condensed|halwa|jalebi|laddoo|barfi|burfi|kheer|payasam|gulab|rasgulla|chikki|ketchup|barbecue sauce", re.I)
UNSWEET = re.compile(r"unsweetened|without added sugar|no sugar added|sugar[- ]free|diet\b", re.I)
def est_added_sugar(name, d):
    sug = d.get("sugar_g") or 0
    if sug <= 0 or UNSWEET.search(name) or not SWEETS.search(name): return 0.0
    lact = min(sug, 0.042 * (d.get("calcium_mg") or 0))
    fruit = min(sug - lact, 3 * (d.get("fiber_g") or 0))
    return max(0.0, sug - lact - fruit)

def log(*a): print(*a, flush=True)

def fetch(urls, name):
    if LOCAL:
        p = os.path.join(LOCAL, name)
        if os.path.exists(p):
            return open(p, "rb").read()
    for u in urls:
        try:
            log("Downloading", u)
            req = urllib.request.Request(u, headers={"User-Agent": "thali-builder"})
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.read()
        except Exception as e:
            log("  failed:", e)
    return None

def conv(v, frm, to):
    frm = (frm or "").lower().replace("µ", "u")
    to = to.lower()
    if to == "kcal":
        return v / 4.184 if frm == "kj" else v
    scale = {"g": 1.0, "mg": 1e-3, "ug": 1e-6, "mcg": 1e-6}
    if frm not in scale or to not in scale:
        return v
    return v * scale[frm] / scale[to]

def rnd(v):
    if v is None: return None          # unknown: the database has no value for this nutrient
    if v != v or v < 0: return 0
    if v >= 100: return round(v)
    if v >= 10: return round(v, 1)
    if v >= 1: return round(v, 2)
    return round(v, 3)

MEAT = r"\b(beef|pork|chicken|turkey|lamb|mutton|goat|ham|bacon|sausages?|veal|meat|meats|duck|goose|venison|bison|bologna|salami|pepperoni|frankfurter|hot ?dogs?|liver|kidneys?|gelatin|lard|pastrami|prosciutto|chorizo|rabbit|quail|pheasant|emu|ostrich|elk|moose|caribou|squirrel|beaver|bear|keema|mince|broth, beef|bone)\b"
FISH = r"\b(fish|salmon|tuna|shrimps?|prawns?|crabs?|lobsters?|cod|tilapia|sardines?|anchov(y|ies)|clams?|oysters?|scallops?|mussels?|squid|octopus|seafood|catfish|trout|mackerel|herring|halibut|pollock|haddock|sole|flounder|snapper|bass|carp|eel|roe|caviar|surimi|crayfish|whitefish|perch|pike|swordfish|mahi|pompano|shark|smelt|sturgeon)\b"
EGG = r"\b(eggs?|omelets?|omelettes?|mayonnaise|meringue|custard|french toast|egg noodles|quiche|frittata)\b"
DAIRY = r"\b(milk|cheese|yogurt|yoghurt|butter|cream|whey|paneer|ghee|curd|kefir|lassi|casein|ice cream|buttermilk|khoa|khoya)\b"
NONMEAT = r"\b(meatless|vegetarian|vegan|plant-based|without meat|no meat|imitation)\b"

def diet_flags(name, cat=""):
    s = (name + " " + (cat or "")).lower()
    s = s.replace("eggplant", "aubergine").replace("peanut butter", "peanut paste").replace("cocoa butter", "cocoa fat").replace("coconut milk", "coconut drink").replace("soymilk", "soy drink").replace("almond milk", "almond drink").replace("oat milk", "oat drink").replace("eggless", "")
    flags = ""
    nm = bool(re.search(NONMEAT, s))
    if not nm and re.search(MEAT, s): flags += "m"
    if not nm and re.search(FISH, s): flags += "f"
    if re.search(EGG, s): flags += "e"
    if re.search(DAIRY, s): flags += "d"
    return flags

SKIP_CAT = re.compile(r"baby ?food|infant formula|human milk", re.I)

def clean_label(s):
    s = re.sub(r"\s+", " ", str(s)).strip().replace(";", ",").replace("=", "-")
    return s[:40]

def portions(food):
    out = []
    for p in food.get("foodPortions") or []:
        g = p.get("gramWeight")
        if not g or g <= 0: continue
        desc = p.get("portionDescription") or ""
        dl = desc.lower()
        if "guideline" in dl: continue
        if "not specified" in dl:
            lab = "1 typical serving"
        elif desc:
            lab = desc
        else:
            amt = p.get("amount") or p.get("value") or 1
            unit = ((p.get("measureUnit") or {}).get("name") or "")
            if unit.lower() in ("undetermined", "unknown"): unit = ""
            mod = p.get("modifier") or ""
            if re.fullmatch(r"\d+", str(mod)): mod = ""
            amt_s = ("%g" % amt) if isinstance(amt, (int, float)) else str(amt)
            lab = " ".join(x for x in [amt_s, unit, mod] if x)
            if desc and not lab.strip(): lab = desc
        lab = clean_label(lab)
        if lab and not any(l == lab for l, _ in out):
            out.append((lab, round(g, 1)))
        if len(out) >= 6: break
    if not out: out = [("100 g", 100)]
    return ";".join(f"{l}={g:g}" for l, g in out)

def usda_rows(src, data):
    lists = [v for v in data.values() if isinstance(v, list)] if isinstance(data, dict) else [data]
    foods = max(lists, key=len) if lists else []
    rows = []
    for f in foods:
        name = (f.get("description") or "").strip()
        if not name: continue
        cat = (f.get("foodCategory") or {}).get("description") or (f.get("wweiaFoodCategory") or {}).get("wweiaFoodCategoryDescription") or ""
        if SKIP_CAT.search(name) or SKIP_CAT.search(cat): continue
        by = {}
        for fn in f.get("foodNutrients") or []:
            nu = fn.get("nutrient") or {}
            num = str(nu.get("number") or "")
            amt = fn.get("amount")
            if amt is None or not num: continue
            by.setdefault(num, (float(amt), nu.get("unitName") or ""))
        vals = []
        for c in COLS:
            v = None
            if c == "omega3_g":
                a = next((by[n] for n in OMEGA3["ala"] if n in by), None)
                v = conv(a[0], a[1], "g") if a else None
            elif c == "epadha_g":
                parts = [by[n] for n in OMEGA3["epadha"] if n in by]
                v = sum(conv(p[0], p[1], "g") for p in parts) if parts else None
            elif c == "addsug_g":
                v = None  # estimated below
            else:
                for n in NUM[c]:
                    if n in by:
                        v = conv(by[n][0], by[n][1], TARGET_UNIT[c]); break
            vals.append(v)
        if vals[0] is None:
            p, cb, ft = (vals[1] or 0), (vals[2] or 0), (vals[3] or 0)
            if p + cb + ft == 0: continue
            vals[0] = 4 * p + 4 * cb + 9 * ft
        # core values default to 0 when absent; vitamins/minerals stay None (unknown) so the app can say "data incomplete"
        core = {"kcal", "protein_g", "carbs_g", "fat_g"}
        vals[COLS.index("addsug_g")] = est_added_sugar(name, dict(zip(COLS, vals)))
        rows.append(["u%s" % f.get("fdcId", name), name, src, diet_flags(name, cat), portions(f)] + [rnd(v if v is not None else (0 if c in core else None)) for c, v in zip(COLS, vals)])
    return rows

def ifct_rows(text):
    rdr = csv.DictReader(io.StringIO(text))
    hdr = [h.strip() for h in (rdr.fieldnames or [])]
    log("IFCT columns (first 60):", hdr[:60])
    # Headers may be plain codes ("enerc") or "Description; code" ("Ascorbic acids (C); vitc")
    H = {}
    for h in hdr:
        code = h.split(";")[-1].strip().lower()
        H.setdefault(code, h)
        H.setdefault(h.strip().lower(), h)
    def col(*names):
        for n in names:
            if n in H: return H[n]
        return None
    pick = {
        "kcal": col("enerc"), "protein_g": col("protcnt", "prot"), "carbs_g": col("choavldf", "choavl", "chocdf"),
        "fat_g": col("fatce", "fat"), "fiber_g": col("fibtg", "fib"), "sugar_g": col("fsugar", "sugar"),
        "sodium_mg": col("na"), "potassium_mg": col("k"), "calcium_mg": col("ca"), "iron_mg": col("fe"),
        "magnesium_mg": col("mg"), "zinc_mg": col("zn"), "vitC_mg": col("vitc"), "vitE_mg": col("tocpha", "vite"),
        "vitK_mcg": col("vitk1", "vitk"), "b12_mcg": col("vitb12", "b12"), "folate_mcg": col("folsum", "fol", "folate"),
        "omega3_g": col("f18d3cn3", "f18d3n3", "f18d3"),
        "satfat_g": col("fasat", "fatsat", "safa", "tsfa", "sfa"),
        "epadha_g": None,
    }
    epa, dha = col("f20d5cn3", "f20d5n3"), col("f22d6cn3", "f22d6n3")
    retol, cartb = col("retol"), col("cartb")
    vitd = [c for c in (col("ergcal"), col("chocal")) if c]
    log("IFCT column mapping:", {k: v for k, v in pick.items()}, "retol:", retol, "cartb:", cartb, "vitD:", vitd)
    namec, codec = col("name"), col("code")
    raw = list(rdr)
    def num(r, c):
        if not c: return 0.0
        try: return float(str(r.get(c, "")).strip() or 0)
        except ValueError:
            m = re.match(r"[-\d.]+", str(r.get(c, "")).strip())
            return float(m.group()) if m else 0.0
    # Unit sanity, checked against the food's own macros rather than guessed:
    # energy ~ 4*protein + 4*carbs + 9*fat when in kcal, ~4.18x that when in kJ
    ratios = []
    for r in raw:
        e = num(r, pick["kcal"]); m = 4*num(r, pick["protein_g"]) + 4*num(r, pick["carbs_g"]) + 9*num(r, pick["fat_g"])
        if e > 0 and m > 20: ratios.append(e / m)
    kj = bool(ratios) and statistics.median(ratios) > 2.5
    # ALA can't exceed total fat when both are in grams; if it often does, it's in mg
    over = [1 for r in raw if num(r, pick["omega3_g"]) > num(r, pick["fat_g"]) * 1.05 and num(r, pick["omega3_g"]) > 0]
    withala = [1 for r in raw if num(r, pick["omega3_g"]) > 0]
    ala_mg = bool(withala) and len(over) > 0.2 * len(withala)
    # Micronutrient units: this IFCT release stores everything in grams per 100 g.
    # Iron is a reliable tell: foods carry ~0.1–20 mg; in grams that's < 0.05.
    irons = [num(r, pick["iron_mg"]) for r in raw if num(r, pick["iron_mg"]) > 0]
    grams = bool(irons) and statistics.median(irons) < 0.05
    log(f"IFCT micronutrients in {'grams (converting to mg/mcg)' if grams else 'mg/mcg as-is'}; median iron {statistics.median(irons) if irons else 0}")
    log(f"IFCT: {len(raw)} rows, energy/macros ratio {statistics.median(ratios) if ratios else 0:.2f} -> {'kJ' if kj else 'kcal'}, omega-3 in {'mg' if ala_mg else 'g'}")
    rows = []
    for r in raw:
        name = (r.get(namec) or "").strip()
        code = (r.get(codec) or "").strip()
        if not name: continue
        vals = []
        for c in COLS:
            if c == "vitA_mcg":
                v = num(r, retol) + num(r, cartb) / 12.0
            elif c == "vitD_mcg":
                v = sum(num(r, x) for x in vitd) if vitd else None
            elif c == "epadha_g":
                v = (num(r, epa) + num(r, dha)) if (epa or dha) else None
                if v is not None and ala_mg: v /= 1000.0
            elif c == "addsug_g":
                v = 0.0  # IFCT foods are raw ingredients
            elif pick.get(c) is None:
                v = None
            else:
                v = num(r, pick.get(c))
                if c == "kcal" and kj: v /= 4.184
                if c == "omega3_g" and ala_mg: v /= 1000.0
            if v is not None and grams and c.endswith("_mg"): v *= 1000.0
            if v is not None and grams and c.endswith("_mcg"): v *= 1e6
            vals.append(v)
        if not vals[0] or vals[0] <= 0: continue
        g = code[:1].upper()
        flags = diet_flags(name)
        if g == "L" and "d" not in flags: flags += "d"
        if g == "M" and "e" not in flags: flags += "e"
        if g in ("N", "O") and "m" not in flags: flags += "m"
        if g in ("P", "Q", "R", "S") and "f" not in flags: flags += "f"
        rows.append([name + " (raw)" if "raw" not in name.lower() and g in "ABCDEFH" else name, "IFCT", flags, "100 g=100"] + [rnd(v) for v in vals] + [code])
    # Sanity report: median of non-zero values per nutrient vs. a plausible range for 100 g of typical foods
    RANGE = {"kcal":(40,450),"protein_g":(1,25),"carbs_g":(2,75),"fat_g":(0.2,20),"fiber_g":(0.5,20),"sugar_g":(0.3,30),
             "sodium_mg":(2,400),"potassium_mg":(80,900),"calcium_mg":(8,300),"iron_mg":(0.3,8),"magnesium_mg":(8,200),
             "zinc_mg":(0.2,5),"vitA_mcg":(0.5,600),"vitC_mg":(0.3,80),"vitD_mcg":(0.01,15),"vitE_mg":(0.05,8),
             "vitK_mcg":(0.3,300),"b12_mcg":(0.05,10),"folate_mcg":(3,250),"omega3_g":(0.002,2),"satfat_g":(0.02,10),"epadha_g":(0.005,3)}
    bad = []
    for j, c in enumerate(COLS):
        if c not in RANGE: continue
        nz = [r[4 + j] for r in rows if r[4 + j] is not None and r[4 + j] > 0]
        if not nz: log(f"  IFCT {c:13s} no data"); continue
        med = statistics.median(nz); lo, hi = RANGE[c]; ok = lo <= med <= hi
        if not ok: bad.append(c)
        log(f"  IFCT {c:13s} median {med:<10g} expected {lo}-{hi}  {'ok' if ok else '⚠ CHECK'}")
    log("IFCT unit check: " + ("ALL OK" if not bad else "⚠ CHECK " + ", ".join(bad)))
    return rows

def main():
    all_rows, ids, counts = [], set(), {}
    for src, urls in USDA:
        blob = fetch(urls, src + ".zip")
        if not blob:
            log(f"WARNING: could not get {src}; skipping"); continue
        zf = zipfile.ZipFile(io.BytesIO(blob))
        jn = next((n for n in zf.namelist() if n.lower().endswith(".json")), None)
        if not jn: log(f"WARNING: no JSON in {src} zip"); continue
        log("Parsing", jn)
        data = json.loads(zf.read(jn))
        rows = usda_rows(src, data)
        for r in rows:
            if r[0] in ids: continue
            ids.add(r[0]); all_rows.append(r)
        counts[src] = len(rows)
        del data
    txt = fetch(IFCT_URLS, "ifct.csv")
    if txt:
        try:
            rows = ifct_rows(txt.decode("utf-8-sig", "replace"))
            for k, r in enumerate(rows):
                all_rows.append(["i" + (r.pop() or str(k))] + r)
            counts["IFCT"] = len(rows)
        except Exception as e:
            log("WARNING: IFCT parse failed:", e)
    else:
        log("WARNING: could not get IFCT 2017; skipping")
    if not all_rows:
        log("ERROR: no foods were built"); sys.exit(1)
    out = {"v": 1, "cols": COLS, "fields": ["id", "name", "src", "diet", "units"] + COLS, "counts": counts, "rows": all_rows}
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    log("Done:", counts, "total", len(all_rows), "->", os.path.getsize(OUT) // 1024, "KB")
    for probe in ("Rice, white", "Chickpeas", "Milk, whole", "Spinach, raw", "Salt, table", "Rice, raw", "Bengal gram", "Spinach (raw)", "Amaranth", "Milk, Cow"):
        hit = next((r for r in all_rows if r[1].startswith(probe)), None)
        if hit: log("  check:", hit[1], "[" + hit[2] + "]", "| kcal", hit[5], "| protein", hit[6], "| fat", hit[8], "| sodium", hit[11], "| iron", hit[14], "| vitC", hit[18], "| omega3", hit[24], "| units", hit[4][:40])

if __name__ == "__main__":
    main()
