"""Classify federal rules and bills: who they target and which way they push.

For any rule or bill text this answers three questions:

  1. Direction: is it a catalyst / stimulus (funding, approvals, tax credits,
     relief, deregulation) or restrictive (bans, limits, new requirements,
     penalties, taxes, tariffs)? Or mixed, or unclear from the text?
  2. Targets: which industries does it name? Each industry is measured with a
     fund that tracks it (banks -> KBE, oil and gas -> XOP, ...). When the text
     names no industry, the agency's sector fund is used instead.
  3. Direction per industry: one rule can restrict one industry and help
     another (vehicle emission limits restrict automakers and help clean
     energy). A short list of known pairs flips the direction for the side
     that benefits, so a rule can be "Mixed by industry".

It is a transparent word list, not a black box: every label carries the words
that produced it, so a wrong label is easy to see and fix here.
"""
from __future__ import annotations

import re

# key -> (label, fund that tracks it, parent SPDR sector, patterns matched on lower-case text)
INDUSTRIES = {
    "banks": ("Banks", "KBE", "XLF", [r"\bbank(s|ing)?\b(?! secrecy)", r"depository institution", r"savings association",
                                      r"credit union", r"capital requirement", r"stress test", r"overdraft", r"basel"]),
    "insurance": ("Insurance", "KIE", "XLF", [r"insurance (company|companies|industry|regulation)", r"\binsurers?\b", r"reinsur"]),
    "brokers": ("Brokers & asset managers", "IAI", "XLF", [r"broker-?dealer", r"investment advis", r"\bsecurities (exchange|market|offering|regulation)", r"stock exchange", r"national securities",
                                                          r"\bfunds?\b.*(investment|money market)", r"private fund", r"fiduciary", r"swap"]),
    "crypto": ("Crypto", "BITO", "XLF", [r"crypto", r"digital asset", r"stablecoin", r"blockchain", r"digital currenc"]),
    "mortgage": ("Mortgage & housing finance", "REM", "XLRE", [r"mortgage", r"fannie mae", r"freddie mac", r"housing finance", r"home loan"]),
    "homebuild": ("Homebuilders", "XHB", "XLY", [r"homebuild", r"residential construction", r"housing (supply|construction)", r"manufactured hous"]),
    "pharma": ("Pharma", "XPH", "XLV", [r"\bdrugs?\b", r"pharmac", r"prescription", r"generic", r"biosimilar", r"maximum fair price", r"340b"]),
    "biotech": ("Biotech", "XBI", "XLV", [r"biolog(ic|ical) product", r"gene therap", r"cell therap", r"vaccine", r"orphan", r"biotech"]),
    "devices": ("Medical devices", "IHI", "XLV", [r"medical device", r"diagnostic", r"laboratory developed", r"durable medical equipment"]),
    "providers": ("Hospitals & health insurers", "IHF", "XLV", [r"medicare advantage", r"medicare part [cd]", r"hospital", r"physician fee",
                                                               r"skilled nursing", r"home health", r"health (plan|insurance)", r"medicaid",
                                                               r"affordable care act", r"\bpbm\b", r"pharmacy benefit"]),
    "oilgas": ("Oil & gas", "XOP", "XLE", [r"\boil\b", r"natural gas", r"petroleum", r"crude", r"\blng\b", r"methane", r"offshore",
                                           r"outer continental shelf", r"pipeline", r"refiner", r"fracking|hydraulic fractur", r"drilling"]),
    "coal": ("Coal & mining", "XME", "XLB", [r"\bcoal\b", r"\bmining\b", r"\bmines?\b", r"critical mineral", r"rare earth", r"uranium"]),
    "steel": ("Steel & metals", "SLX", "XLB", [r"\bsteel\b", r"alumin", r"\bcopper\b", r"section 232"]),
    "chemicals": ("Chemicals", "XLB", "XLB", [r"chemical", r"pesticide", r"\bpfas\b", r"perfluoro", r"toxic substances", r"\btsca\b"]),
    "cleanenergy": ("Clean energy", "ICLN", "XLU", [r"renewable", r"clean energy", r"\bsolar\b", r"\bwind\b", r"electric vehicle", r"\bev\b",
                                                   r"battery|batteries", r"hydrogen", r"energy storage", r"clean electricity", r"carbon capture"]),
    "utilities": ("Utilities", "XLU", "XLU", [r"electric (utilit|power|grid|reliab)", r"transmission", r"power plant", r"generating unit",
                                              r"interconnection", r"public utilit", r"wholesale electric"]),
    "nuclear": ("Nuclear", "NLR", "XLU", [r"nuclear", r"reactor"]),
    "semis": ("Semiconductors", "SMH", "XLK", [r"semiconductor", r"\bchips?\b", r"advanced computing", r"integrated circuit", r"chips act"]),
    "software": ("Software & cloud", "IGV", "XLK", [r"software", r"cloud", r"artificial intelligence", r"\bai\b", r"cybersecurity", r"data broker",
                                                   r"personal data", r"privacy"]),
    "internet": ("Internet & social media", "FDN", "XLC", [r"internet", r"social media", r"online platform", r"broadband", r"net neutrality",
                                                         r"section 230", r"app store", r"online"]),
    "telecom": ("Telecom", "IYZ", "XLC", [r"telecommunicat", r"spectrum", r"wireless", r"\bcarriers?\b.*(wireless|telephone)",
                                          r"universal service", r"robocall", r"satellite"]),
    "media": ("Media & broadcasting", "XLC", "XLC", [r"broadcast", r"television", r"\bcable\b", r"radio", r"media ownership"]),
    "autos": ("Autos", "CARZ", "XLY", [r"motor vehicle", r"automo", r"light-duty", r"medium-duty", r"heavy-duty", r"fuel economy", r"\bcafe\b",
                                        r"vehicle safety", r"\btires?\b"]),
    "airlines": ("Airlines", "JETS", "XLI", [r"airline", r"air carrier", r"aviation", r"airport", r"aircraft", r"passenger"]),
    "transport": ("Rail, trucking & shipping", "IYT", "XLI", [r"railroad", r"\brail\b", r"truck", r"motor carrier", r"shipping", r"maritime",
                                                            r"vessel", r"freight", r"hazardous materials"]),
    "defense": ("Defense & aerospace", "ITA", "XLI", [r"defense", r"military", r"armed forces", r"national defense authorization", r"missile",
                                                     r"weapons?", r"defense contractor", r"munitions"]),
    "retail": ("Retail", "XRT", "XLY", [r"retail", r"consumer product", r"e-commerce", r"junk fee", r"price gouging", r"de minimis"]),
    "food": ("Food & beverages", "PBJ", "XLP", [r"\bfood\b", r"beverage", r"\bmeat\b", r"poultry", r"\bdairy\b", r"nutrition", r"\bsnap\b",
                                               r"school lunch", r"infant formula", r"\bsugar\b"]),
    "agri": ("Agriculture", "MOO", "XLP", [r"agricultur", r"\bfarm", r"\bcrop", r"livestock", r"fertilizer", r"ethanol", r"renewable fuel",
                                          r"biofuel", r"\bgrain", r"soybean", r"\bcorn\b"]),
    "tobacco": ("Tobacco & alcohol", "XLP", "XLP", [r"tobacco", r"cigar", r"nicotine", r"vap(e|ing)", r"menthol", r"alcohol", r"distilled spirits",
                                                   r"\bwine\b", r"\bbeer\b"]),
    "reits": ("Real estate", "XLRE", "XLRE", [r"real estate", r"commercial property", r"\breits?\b", r"rental housing", r"landlord"]),
    "gaming": ("Travel & leisure", "PEJ", "XLY", [r"cruise", r"hotel", r"travel", r"gaming", r"casino", r"sports betting", r"restaurant"]),
}

# Direction cues. Words in the title count double. Patterns are lower case.
STIMULUS = [
    r"dereg", r"rescind|rescission", r"\brepeal", r"withdraw", r"\bdelay", r"postpone", r"extension of (the )?(compliance|deadline)",
    r"exempt", r"\brelief\b", r"streamlin", r"reduc\w* (the )?(regulatory )?burden", r"flexib", r"moderniz", r"unleash", r"accelerat",
    r"design certification", r"\bapproval of\b", r"\bapprov(al|e[ds]?) (of|for) (new |the )?(drug|device|product|application|pipeline|project|merger|lease)", r"authoriz\w* (the )?(use|sale|marketing|construction)", r"\bgrants?\b", r"\bloans?\b", r"loan guarantee", r"subsid",
    r"tax credit", r"\bcredits?\b", r"incentive", r"\bfunding\b", r"appropriat", r"reauthoriz", r"\bexpand", r"expansion",
    r"increase\w* (in )?(payment|reimbursement|rate|volume|access|supply|production)", r"payment update", r"\bpromot", r"lease sale",
    r"leasing program", r"permit(ting)? reform", r"remov\w* (barrier|restriction|requirement)", r"\bsafe harbor",
    r"domestic (production|manufacturing)", r"made in america", r"buy american", r"\bboost",
    r"rollback|roll back", r"rate increase", r"lower\w* (cost|tax)", r"tax cut", r"deduction",
]
RESTRICTIVE = [
    r"prohibit", r"\bbans?\b|\bbanned\b|\bbanning\b", r"restrict", r"\blimit", r"\bcaps?\b(?!ital)", r"emission", r"pollut", r"greenhouse",
    r"standards? of performance", r"performance standard", r"safety standard", r"\brequire", r"mandat", r"disclos", r"reporting requirement",
    r"recordkeeping", r"penalt", r"enforcement", r"\bfees?\b(?! schedule)", r"\btariffs?\b", r"(customs|import|antidumping|countervailing) dut", r"antidumping",
    r"\bstandards?\b", r"regulatory capital", r"\bcontrols?\b",
    r"sanction", r"export control", r"entity list", r"price negotiation", r"maximum fair price", r"capital requirement",
    r"liquidity", r"stress capital", r"\bclimate\b", r"fiduciary", r"junk fee", r"overdraft", r"late fee", r"net neutrality",
    r"antitrust", r"merger", r"moratorium", r"\bsuspend", r"revok", r"\brecall", r"tighten", r"crack ?down", r"\bpreventing\b",
    r"accountability", r"\bpaygo\b", r"payment reduction", r"reduc\w* (payment|reimbursement|rate)", r"tax increase", r"\bexcise",
    r"windfall", r"surcharge", r"oversight", r"investigat", r"\bstop\b", r"\bend(ing)? (the )?(sale|use)",
]
# Verbs that undo a rule. "Rescission of emission standards" is stimulus for the regulated
# industry; "repeal of tax credits" is restrictive for the industry that got them.
UNDO = re.compile(r"\b(rescind\w*|rescission|repeal\w*|withdraw\w*|rollback|roll back|remov\w*|eliminat\w*|terminat\w*|delay\w*|"
                  r"postpone\w*|exempt\w*|suspen\w*|(revis|exten)\w* .{0,25}(deadline|compliance)|reconsider\w*|sunset|phase.?out|end(ing)?)\b")
BENEFIT = re.compile(r"tax credit|\bcredits?\b|subsid|incentive|\bgrants?\b|funding|loan guarantee|rebate")
_S = [re.compile(p) for p in STIMULUS]
_R = [re.compile(p) for p in RESTRICTIVE]

# Known two-sided rules: when the pattern matches, these industries move the
# OPPOSITE way to the rule's overall direction (-1) or the same way (+1),
# and are added as targets even if the text didn't name them.
CROSS = [
    (r"emission|greenhouse|methane|carbon|clean air|air pollution|fuel economy|\bcafe\b",
     {"oilgas": 1, "autos": 1, "coal": 1, "cleanenergy": -1}),
    (r"renewable fuel|biofuel|ethanol", {"agri": -1, "oilgas": 1}),
    (r"\btariffs?\b|antidumping|countervailing dut|section 232|section 301|(customs|import) dut",
     {"steel": -1, "retail": 1, "autos": 1}),
    (r"export control|entity list|advanced computing", {"semis": 1}),
    (r"lease sale|leasing program|outer continental shelf|drilling", {"oilgas": 1}),
    (r"offshore wind|wind energy", {"cleanenergy": 1}),
]
_CROSS = [(re.compile(p), m) for p, m in CROSS]
_IND = {k: [re.compile(p) for p in v[3]] for k, v in INDUSTRIES.items()}

# Congress.gov policy areas -> industries, used when a bill's own text names none.
POLICY_AREAS = {
    "Finance and Financial Sector": ["banks", "brokers"],
    "Health": ["providers", "pharma"],
    "Energy": ["oilgas", "utilities"],
    "Environmental Protection": ["oilgas", "chemicals"],
    "Armed Forces and National Security": ["defense"],
    "Agriculture and Food": ["agri", "food"],
    "Transportation and Public Works": ["transport", "airlines"],
    "Science, Technology, Communications": ["telecom", "software"],
    "Housing and Community Development": ["homebuild", "mortgage"],
    "Foreign Trade and International Finance": ["steel", "retail"],
    "Commerce": ["retail"],
    "Taxation": [],
    "Economics and Public Finance": [],
}


def _hits(pats, text):
    """The words each matching pattern found (one per pattern)."""
    out = []
    for p in pats:
        m = p.search(text)
        if m:
            out.append(m.group(0).strip())
    return out


def classify(title: str, body: str = "", extra: str = "", fallback: list[str] | None = None,
             policy_area: str = "") -> dict:
    """Direction, confidence, matched cues, and per-industry targets for one rule or bill.

    title: the headline (counts double). body: abstract or summary. extra: topics or
    subjects (used for industries only). fallback: sector funds from the agency map.
    """
    t, b = (title or "").lower(), (body or "").lower()
    s_t, s_b = _hits(_S, t), _hits(_S, b)
    r_t, r_b = _hits(_R, t), [w for w in _hits(_R, b) if not w.startswith("require")]   # almost every rule "requires"
    s = 2 * len(s_t) + len(set(s_b) - set(s_t))
    r = 2 * len(r_t) + len(set(r_b) - set(r_t))
    undo = UNDO.search(t)
    if undo:
        # The title undoes something: the thing undone sets the direction.
        if BENEFIT.search(t) and not r_t:
            s, r = 0, r + 3
        else:
            s, r = s + 3, max(0, r - 2 * len(r_t))
    if s == 0 and r == 0:
        direction = "Unclear"
    elif s >= 2 * r and s >= 1:
        direction = "Stimulus"
    elif r >= 2 * s and r >= 1:
        direction = "Restrictive"
    else:
        direction = "Mixed"
    win, lose = max(s, r), min(s, r)
    conf = "High" if direction in ("Stimulus", "Restrictive") and win >= 3 and lose == 0 \
        else "Medium" if direction in ("Stimulus", "Restrictive") else "Low"

    head = f"{t}\n{(extra or '').lower()}"
    sectors = set(fallback or [])
    found = set()
    for k, pats in _IND.items():
        if any(p.search(head) for p in pats):
            found.add(k)                       # named in the title, topics or subjects
        elif b and (sum(1 for p in pats if p.search(b)) >= 2 or (INDUSTRIES[k][2] in sectors and any(p.search(b) for p in pats))):
            found.add(k)                       # named in the summary more than in passing, or by its own regulator
    if len(found) > 6:            # omnibus / appropriations text names everything: keep title matches only
        found = {k for k, pats in _IND.items() if any(p.search(t) for p in pats)}
    if not found and policy_area in POLICY_AREAS:
        found = set(POLICY_AREAS[policy_area])
    sign = {"Stimulus": 1, "Restrictive": -1}.get(direction, 0)
    targets = {k: sign for k in found}
    cross = []
    for pat, m in _CROSS:
        if pat.search(f"{t}\n{b}"):
            for k, rel in m.items():
                if rel > 0 and k not in found:
                    continue          # only the side that benefits is added uninvited
                targets[k] = sign * rel if sign else 0
                if rel < 0:
                    cross.append(k)
    out = []
    for k, sg in targets.items():
        label, fund, sector, _ = INDUSTRIES[k]
        out.append({"ind": k, "fund": fund, "dir": "Stimulus" if sg > 0 else "Restrictive" if sg < 0 else direction})
    if not found:            # nothing named directly: the regulator's own sectors carry the base direction
        for f in fallback or []:
            out.append({"ind": "sector:" + f, "fund": f, "dir": direction})
    dirs = {o["dir"] for o in out}
    # (when only the benefiting side was named, the regulated sectors above make the split visible)
    by_industry = "Stimulus" in dirs and "Restrictive" in dirs
    return {"dir": "Mixed" if by_industry and direction != "Unclear" else direction,
            "base": direction, "conf": conf, "split": by_industry,
            "cues": {"s": sorted(set(s_t + s_b))[:6], "r": sorted(set(r_t + r_b))[:6]},
            "targets": out}


def industry_funds() -> list[str]:
    return sorted({v[1] for v in INDUSTRIES.values()})


def label(key: str) -> str:
    if key.startswith("sector:"):
        return key[7:] + " sector"
    return INDUSTRIES[key][0]


SECTOR_NAMES = {
    "XLK": "Technology", "XLC": "Communications", "XLY": "Consumer discretionary", "XLP": "Consumer staples",
    "XLV": "Health care", "XLF": "Financials", "XLE": "Energy", "XLI": "Industrials", "XLB": "Materials",
    "XLU": "Utilities", "XLRE": "Real estate",
}
INDUSTRY_FUND_NAMES = {**SECTOR_NAMES, **{v[1]: v[0] for v in INDUSTRIES.values() if v[1] not in SECTOR_NAMES}}


# SEC SIC code ranges -> industry key, to place the companies insiders and officials trade.
SIC_RANGES = [
    ((100, 999), "agri"), ((1000, 1099), "coal"), ((1220, 1241), "coal"), ((1311, 1389), "oilgas"), ((1400, 1499), "coal"),
    ((1520, 1531), "homebuild"), ((2000, 2079), "food"), ((2080, 2085), "tobacco"), ((2086, 2099), "food"),
    ((2100, 2199), "tobacco"), ((2800, 2829), "chemicals"), ((2833, 2834), "pharma"), ((2835, 2836), "biotech"),
    ((2840, 2869), "chemicals"), ((2870, 2879), "agri"), ((2880, 2899), "chemicals"), ((2900, 2999), "oilgas"),
    ((3310, 3399), "steel"), ((3480, 3489), "defense"), ((3570, 3579), "software"), ((3661, 3669), "telecom"),
    ((3672, 3679), "semis"), ((3711, 3716), "autos"), ((3720, 3729), "defense"), ((3760, 3769), "defense"),
    ((3812, 3812), "defense"), ((3826, 3826), "devices"), ((3841, 3851), "devices"), ((4011, 4499), "transport"),
    ((4512, 4522), "airlines"), ((4600, 4619), "oilgas"), ((4700, 4799), "transport"), ((4800, 4832), "telecom"),
    ((4833, 4841), "media"), ((4842, 4899), "telecom"), ((4900, 4921), "utilities"), ((4922, 4925), "oilgas"),
    ((4926, 4999), "utilities"), ((5200, 5811), "retail"), ((5812, 5813), "gaming"), ((5814, 5999), "retail"),
    ((6020, 6099), "banks"), ((6141, 6159), "banks"), ((6162, 6163), "mortgage"), ((6200, 6299), "brokers"),
    ((6311, 6323), "insurance"), ((6324, 6324), "providers"), ((6325, 6411), "insurance"), ((6500, 6553), "reits"),
    ((6798, 6798), "reits"), ((7011, 7011), "gaming"), ((7370, 7371), "internet"), ((7372, 7373), "software"),
    ((7374, 7374), "internet"), ((7375, 7379), "software"), ((7990, 7999), "gaming"), ((8000, 8099), "providers"),
    ((8731, 8731), "biotech"),
]


def sic_industry(sic) -> str | None:
    try:
        sic = int(sic)
    except (TypeError, ValueError):
        return None
    for (lo, hi), key in SIC_RANGES:
        if lo <= sic <= hi:
            return key
    return None
