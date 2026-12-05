"""French verb tables (part of issue #110): deterministic conjugation.

No NLP package and no LLM: regular patterns plus a table of irregular verbs.
It sits next to ``sep_verbs.py`` (German) rather than in ``languages/``, where
every module is a language profile.
The French Reader (#115) uses :func:`forms` to recognise inflected forms;
the présent drill (#110) and the tutor can use :func:`conjugate`.

Tenses: ``present``, ``imparfait``, ``futur``, ``conditionnel``, plus the
past participle (with agreement: *pris, prise, pris, prises*) and the present
participle.  More tenses (subjonctif, passé simple) can be added as another
entry in :data:`TENSES` and one more function; the tables below already hold
what they need (stems).

Regular verbs
-------------
* **-er** (*parler*), with the spelling changes: *-cer* (*nous commençons*),
  *-ger* (*nous mangeons*), *e + consonant* (*je lève*, *j'achète*;
  *appeler* and *jeter* and most other *-eler / -eter* verbs double the
  consonant: *j'appelle*, *je jette*), *é + consonant* (*je préfère*, futur
  *préférerai*; the 1990 spelling *préfèrerai* is accepted by :func:`forms`),
  *-oyer / -uyer* (*je nettoie*), *-ayer* (*je paie* and *je paye*).
* **-ir** like *finir* (*nous finissons*) for any *-ir* verb not in the table.
* **-dre** like *vendre* (*il vend*) for any *-dre* verb not in the table
  (except *-oudre* and *-indre*, which are irregular).

Anything else (an *-oir* or *-re* verb not in the table) gives ``None``: the
callers then fall back to the infinitive alone instead of guessing.

Irregular verbs
---------------
Each model replaces a suffix of the infinitive, so a family shares one line:
*venir* gives *devenir, tenir, obtenir, …*; *prendre* gives *apprendre,
comprendre, …*.  A verb not listed but ending in a family's suffix (e.g.
*redevenir*, *retranscrire*) uses that family too (:data:`FAMILY_SUFFIXES`).

Reflexive verbs are given as *se lever* / *s'asseoir* or without the pronoun;
the forms are the verb's own (the pronoun is a separate word in a text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

from german_pipeline.languages import strip_marks

PERSONS: tuple[str, ...] = ("je", "tu", "il", "nous", "vous", "ils")
TENSES: tuple[str, ...] = ("present", "imparfait", "futur", "conditionnel")

_IMP_ENDINGS = ("ais", "ais", "ait", "ions", "iez", "aient")
_FUT_ENDINGS = ("ai", "as", "a", "ons", "ez", "ont")
_VOWELS = "aeiouéèêëàâäîïôöûùüœæ"
_CONS = f"[^{_VOWELS}y]"

#: Verbs with an *h aspiré*: no elision before them (*je hais*, *je hurle*).
H_ASPIRE_VERBS = frozenset("""
    hacher hair haleter hanter harceler hasarder hater hausser hennir heurter hisser hurler
    huer
""".split())


@dataclass(frozen=True)
class Model:
    """One conjugation model: *suffix* of the infinitive is replaced by the
    endings below.  ``None`` in :attr:`present` means the person has no form
    (*il faut*)."""

    name: str
    suffix: str
    present: tuple[Optional[str], ...]
    pp: tuple[str, ...]                 # past participle: one form, or m/f/m.pl/f.pl
    fut: Optional[str] = None           # futur stem ending (default: from the infinitive)
    imp: Optional[str] = None           # imparfait stem ending (default: from "nous")
    ppr: Optional[str] = None           # present participle ending (default: "nous" stem + ant)
    pp_agrees: bool = True              # été, pu, ri … never change


def _m(name: str, suffix: str, present: str, pp: str, fut: Optional[str] = None,
       imp: Optional[str] = None, ppr: Optional[str] = None, agrees: bool = True) -> Model:
    return Model(name, suffix, tuple(None if p == "-" else p for p in present.split("|")),
                 tuple(pp.split("|")), fut, imp, ppr, agrees)


#: model -> its infinitives (the first is the model's own name).
_FAMILIES: tuple[tuple[Model, str], ...] = (
    (_m("être", "être", "suis|es|est|sommes|êtes|sont", "été", "ser", "ét", "étant", agrees=False),
     "être"),
    (_m("avoir", "avoir", "ai|as|a|avons|avez|ont", "eu", "aur", ppr="ayant"), "avoir"),
    (_m("aller", "aller", "vais|vas|va|allons|allez|vont", "allé", "ir"), "aller"),
    (_m("faire", "faire", "fais|fais|fait|faisons|faites|font", "fait", "fer"),
     "faire défaire refaire satisfaire"),
    (_m("pouvoir", "pouvoir", "peux|peux|peut|pouvons|pouvez|peuvent", "pu", "pourr", agrees=False),
     "pouvoir"),
    (_m("vouloir", "vouloir", "veux|veux|veut|voulons|voulez|veulent", "voulu", "voudr"), "vouloir"),
    (_m("savoir", "savoir", "sais|sais|sait|savons|savez|savent", "su", "saur", ppr="sachant"),
     "savoir"),
    (_m("devoir", "devoir", "dois|dois|doit|devons|devez|doivent", "dû|due|dus|dues", "devr"),
     "devoir"),
    (_m("recevoir", "cevoir", "çois|çois|çoit|cevons|cevez|çoivent", "çu", "cevr"),
     "recevoir apercevoir décevoir concevoir"),
    (_m("voir", "voir", "vois|vois|voit|voyons|voyez|voient", "vu", "verr"), "voir revoir entrevoir"),
    (_m("prévoir", "voir", "vois|vois|voit|voyons|voyez|voient", "vu", "voir"), "prévoir"),
    (_m("valoir", "aloir", "aux|aux|aut|alons|alez|alent", "alu", "audr"), "valoir"),
    (_m("falloir", "falloir", "-|-|faut|-|-|-", "fallu", "faudr", "fall", "-", agrees=False), "falloir"),
    (_m("pleuvoir", "pleuvoir", "-|-|pleut|-|-|pleuvent", "plu", "pleuvr", "pleuv", "pleuvant",
        agrees=False), "pleuvoir"),
    (_m("venir", "enir", "iens|iens|ient|enons|enez|iennent", "enu", "iendr"),
     "venir devenir revenir prévenir convenir souvenir parvenir intervenir survenir "
     "tenir obtenir retenir maintenir contenir appartenir soutenir détenir entretenir"),
    (_m("prendre", "prendre", "prends|prends|prend|prenons|prenez|prennent", "pris"),
     "prendre apprendre comprendre surprendre reprendre entreprendre"),
    (_m("mettre", "mettre", "mets|mets|met|mettons|mettez|mettent", "mis"),
     "mettre permettre promettre admettre remettre soumettre transmettre commettre"),
    (_m("battre", "battre", "bats|bats|bat|battons|battez|battent", "battu"),
     "battre combattre abattre débattre"),
    (_m("partir", "tir", "s|s|t|tons|tez|tent", "ti"),
     "partir sortir sentir mentir repartir ressentir consentir ressortir"),
    (_m("dormir", "mir", "s|s|t|mons|mez|ment", "mi"), "dormir endormir rendormir"),
    (_m("servir", "vir", "s|s|t|vons|vez|vent", "vi"), "servir desservir"),
    (_m("ouvrir", "rir", "re|res|re|rons|rez|rent", "ert"),
     "ouvrir rouvrir couvrir découvrir recouvrir offrir souffrir"),
    (_m("cueillir", "cueillir", "cueille|cueilles|cueille|cueillons|cueillez|cueillent", "cueilli",
        "cueiller"), "cueillir accueillir recueillir"),
    (_m("courir", "courir", "cours|cours|court|courons|courez|courent", "couru", "courr"),
     "courir parcourir secourir accourir recourir"),
    (_m("mourir", "mourir", "meurs|meurs|meurt|mourons|mourez|meurent", "mort", "mourr"), "mourir"),
    (_m("acquérir", "quérir", "quiers|quiers|quiert|quérons|quérez|quièrent", "quis", "querr"),
     "acquérir conquérir"),
    (_m("fuir", "fuir", "fuis|fuis|fuit|fuyons|fuyez|fuient", "fui"), "fuir enfuir"),
    (_m("haïr", "haïr", "hais|hais|hait|haïssons|haïssez|haïssent", "haï"), "haïr"),
    (_m("connaître", "aître", "ais|ais|aît|aissons|aissez|aissent", "u"),
     "connaître reconnaître paraître apparaître disparaître"),
    (_m("naître", "naître", "nais|nais|naît|naissons|naissez|naissent", "né"), "naître renaître"),
    (_m("conduire", "uire", "uis|uis|uit|uisons|uisez|uisent", "uit"),
     "conduire construire produire traduire détruire réduire introduire séduire instruire cuire "
     "reproduire déduire"),
    (_m("nuire", "nuire", "nuis|nuis|nuit|nuisons|nuisez|nuisent", "nui", agrees=False), "nuire"),
    (_m("craindre", "indre", "ins|ins|int|ignons|ignez|ignent", "int"),
     "craindre plaindre contraindre peindre éteindre atteindre teindre feindre joindre rejoindre"),
    (_m("écrire", "crire", "cris|cris|crit|crivons|crivez|crivent", "crit"),
     "écrire décrire inscrire prescrire"),
    (_m("dire", "dire", "dis|dis|dit|disons|dites|disent", "dit"), "dire redire"),
    (_m("interdire", "dire", "dis|dis|dit|disons|disez|disent", "dit"),
     "interdire prédire contredire"),
    (_m("lire", "lire", "lis|lis|lit|lisons|lisez|lisent", "lu"), "lire relire élire"),
    (_m("rire", "rire", "ris|ris|rit|rions|riez|rient", "ri", agrees=False), "rire sourire"),
    (_m("suivre", "suivre", "suis|suis|suit|suivons|suivez|suivent", "suivi"), "suivre poursuivre"),
    (_m("vivre", "vivre", "vis|vis|vit|vivons|vivez|vivent", "vécu"), "vivre revivre survivre"),
    (_m("croire", "croire", "crois|crois|croit|croyons|croyez|croient", "cru"), "croire"),
    (_m("boire", "boire", "bois|bois|boit|buvons|buvez|boivent", "bu"), "boire"),
    (_m("plaire", "plaire", "plais|plais|plaît|plaisons|plaisez|plaisent", "plu", agrees=False),
     "plaire déplaire"),
    (_m("taire", "taire", "tais|tais|tait|taisons|taisez|taisent", "tu"), "taire"),
    (_m("conclure", "clure", "clus|clus|clut|cluons|cluez|cluent", "clu"), "conclure exclure"),
    (_m("inclure", "clure", "clus|clus|clut|cluons|cluez|cluent", "clus"), "inclure"),
    (_m("résoudre", "soudre", "sous|sous|sout|solvons|solvez|solvent", "solu"), "résoudre"),
    (_m("rompre", "rompre", "romps|romps|rompt|rompons|rompez|rompent", "rompu"),
     "rompre interrompre corrompre"),
    (_m("vaincre", "vaincre", "vaincs|vaincs|vainc|vainquons|vainquez|vainquent", "vaincu"),
     "vaincre convaincre"),
    (_m("asseoir", "asseoir", "assieds|assieds|assied|asseyons|asseyez|asseyent", "assis", "assiér"),
     "asseoir"),
    (_m("envoyer", "envoyer", "envoie|envoies|envoie|envoyons|envoyez|envoient", "envoyé", "enverr"),
     "envoyer renvoyer"),
)

#: Other accepted forms of a verb in the table (literary *je puis*).
EXTRA_FORMS: dict[str, frozenset[str]] = {"pouvoir": frozenset({"puis"})}

#: Every irregular verb in the table -> its model.
IRREGULAR: dict[str, Model] = {inf: model for model, members in _FAMILIES for inf in members.split()}

_MODELS = {model.name: model for model, _ in _FAMILIES}
#: A verb not in the table but ending in one of these is conjugated like the
#: family (*redevenir*, *retranscrire*); longest suffix first.
FAMILY_SUFFIXES: tuple[tuple[str, Model], ...] = tuple(sorted(
    ((s, _MODELS[n]) for s, n in (
        ("venir", "venir"), ("tenir", "venir"), ("prendre", "prendre"), ("mettre", "mettre"),
        ("battre", "battre"), ("crire", "écrire"), ("uire", "conduire"), ("indre", "craindre"),
        ("cevoir", "recevoir"), ("aître", "connaître"), ("courir", "courir"), ("quérir", "acquérir"),
        ("ouvrir", "ouvrir"), ("couvrir", "ouvrir"), ("offrir", "ouvrir"), ("dormir", "dormir"),
        ("sentir", "partir"), ("partir", "partir"), ("sortir", "partir"), ("servir", "servir"),
        ("cueillir", "cueillir"), ("vivre", "vivre"), ("suivre", "suivre"), ("rompre", "rompre"),
        ("vaincre", "vaincre"), ("faire", "faire"),
    )), key=lambda p: -len(p[0])))

# -eler / -eter verbs that take è instead of doubling the consonant.
_E_GRAVE = frozenset("""
    acheter racheter geler dégeler congeler surgeler peler modeler harceler déceler ciseler
    crocheter haleter marteler fureter celer receler
""".split())

_APOSTROPHES = re.compile(r"['’ʼ]")
_REFLEXIVE = re.compile(r"^(?:se\s+|s')")


def split_reflexive(infinitive: str) -> tuple[str, bool]:
    """``"se lever"`` -> ``("lever", True)``; ``"s’asseoir"`` -> ``("asseoir", True)``."""
    s = _APOSTROPHES.sub("'", " ".join(infinitive.lower().split()))
    bare = _REFLEXIVE.sub("", s)
    return bare, bare != s


# ---------------------------------------------------------------------------
# Building one verb
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Verb:
    infinitive: str
    pattern: str                          # "-er", "-ir", "-re" or the irregular model's name
    present: tuple[Optional[str], ...]
    fut_stem: Optional[str]
    imp_stem: Optional[str]               # None: no imparfait (no "nous" form and no override)
    pp: tuple[str, ...]
    pp_agrees: bool
    ppr: Optional[str]
    variants: frozenset[str] = frozenset()   # other accepted spellings (paye, préfèrerai, connait)


def _model_for(inf: str) -> Optional[Model]:
    if inf in IRREGULAR:
        return IRREGULAR[inf]
    for suffix, model in FAMILY_SUFFIXES:
        if inf.endswith(suffix) and len(inf) > len(suffix):
            return model
    return None


def _from_model(inf: str, model: Model) -> _Verb:
    base = inf[: len(inf) - len(model.suffix)]
    present = tuple(None if e is None else base + e for e in model.present)
    nous = present[3]
    imp = base + model.imp if model.imp else (nous[:-3] if nous else None)
    if model.ppr == "-":
        ppr = None
    elif model.ppr:
        ppr = base + model.ppr
    else:
        ppr = nous[:-3] + "ant" if nous else None
    fut = base + model.fut if model.fut else (inf[:-1] if inf.endswith("e") else inf)
    pp = tuple(base + p for p in model.pp)
    return _Verb(inf, model.name, present, fut, imp, pp, model.pp_agrees, ppr)


def _er(inf: str) -> _Verb:
    stem = inf[:-2]
    nous_stem = stem[:-1] + "ç" if stem.endswith("c") else stem + "e" if stem.endswith("g") else stem
    stressed, fut, variants = stem, inf, set()
    if re.search(r"[ou]y$", stem):                                # nettoyer, ennuyer
        stressed = stem[:-1] + "i"
        fut = stressed + "er"
    elif stem.endswith("ay"):                                     # payer: paie / paye
        stressed = stem[:-1] + "i"
        fut = stressed + "er"
        variants |= {stem + e for e in ("e", "es", "ent")}
        variants |= {stem + "er" + e for e in _FUT_ENDINGS + _IMP_ENDINGS}
    elif m := re.search(f"é({_CONS}+)$", stem):                   # préférer
        stressed = stem[: m.start()] + "è" + m.group(1)
        variants |= {stressed + "er" + e for e in _FUT_ENDINGS + _IMP_ENDINGS}
    elif m := re.search(f"e({_CONS})$", stem):                    # lever, appeler
        if inf.endswith(("eler", "eter")) and inf not in _E_GRAVE:
            stressed = stem + stem[-1]
        else:
            stressed = stem[: m.start()] + "è" + m.group(1)
        fut = stressed + "er"
    present = (stressed + "e", stressed + "es", stressed + "e", nous_stem + "ons", stem + "ez",
               stressed + "ent")
    return _Verb(inf, "-er", present, fut, nous_stem, (stem + "é",), True, nous_stem + "ant",
                 frozenset(variants))


def _ir(inf: str) -> _Verb:
    stem = inf[:-2]
    present = tuple(stem + e for e in ("is", "is", "it", "issons", "issez", "issent"))
    return _Verb(inf, "-ir", present, inf, stem + "iss", (stem + "i",), True, stem + "issant")


def _dre(inf: str) -> _Verb:
    stem = inf[:-2]
    present = tuple(stem + e for e in ("s", "s", "", "ons", "ez", "ent"))
    return _Verb(inf, "-re", present, inf[:-1], stem, (stem + "u",), True, stem + "ant")


@lru_cache(maxsize=4096)
def _verb(infinitive: str) -> Optional[_Verb]:
    inf, _ = split_reflexive(infinitive)
    if not inf or not re.fullmatch(r"[^\W\d_]+", inf):
        return None
    model = _model_for(inf)
    if model is not None:
        return _from_model(inf, model)
    if inf.endswith("er") and len(inf) > 2:
        return _er(inf)
    if inf.endswith("ir") and not inf.endswith("oir") and len(inf) > 2:
        return _ir(inf)
    if inf.endswith("dre") and not inf.endswith(("oudre", "indre")) and len(inf) > 3:
        return _dre(inf)
    return None


def _imparfait(v: _Verb) -> Optional[tuple[str, ...]]:
    if v.imp_stem is None:
        return None
    soft = v.imp_stem
    if soft.endswith("ç"):
        soft = soft[:-1] + "c"                    # commençais, but commencions
    elif soft.endswith("ge") and v.infinitive.endswith("ger"):
        soft = soft[:-1]                          # mangeais, but mangions
    return tuple((soft if e.startswith("i") else v.imp_stem) + e for e in _IMP_ENDINGS)


def _only_where_present(v: _Verb, forms: tuple[str, ...]) -> tuple[Optional[str], ...]:
    """Defective verbs (*falloir*, *pleuvoir*) have only the persons of their présent."""
    return tuple(f if p is not None else None for f, p in zip(forms, v.present))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def is_known(infinitive: str) -> bool:
    """True when :func:`conjugate` can conjugate *infinitive*."""
    return _verb(infinitive) is not None


def is_irregular(infinitive: str) -> bool:
    v = _verb(infinitive)
    return v is not None and v.pattern not in ("-er", "-ir", "-re")


def pattern(infinitive: str) -> Optional[str]:
    """``"-er"``, ``"-ir"`` (like *finir*), ``"-re"`` (like *vendre*), or the
    irregular model it follows (``"venir"`` for *obtenir*)."""
    v = _verb(infinitive)
    return v.pattern if v else None


def conjugate(infinitive: str, tense: str = "present") -> Optional[dict[str, Optional[str]]]:
    """The six persons of *tense* (``je`` … ``ils``; ``None`` where the verb
    has no form), or ``None`` for a verb the tables can't conjugate."""
    if tense not in TENSES:
        raise ValueError(f"tense must be one of {', '.join(TENSES)}")
    v = _verb(infinitive)
    if v is None:
        return None
    if tense == "present":
        forms: tuple[Optional[str], ...] = v.present
    elif tense == "imparfait":
        imp = _imparfait(v)
        forms = _only_where_present(v, imp) if imp else (None,) * 6
    else:
        ends = _FUT_ENDINGS if tense == "futur" else _IMP_ENDINGS
        forms = _only_where_present(v, tuple(v.fut_stem + e for e in ends))
    return dict(zip(PERSONS, forms))


def participle(infinitive: str) -> Optional[str]:
    """The past participle (masculine singular): *parlé, fini, vendu, pris*."""
    v = _verb(infinitive)
    return v.pp[0] if v else None


def participle_forms(infinitive: str) -> tuple[str, ...]:
    """The past participle with agreement: masculine, feminine, masculine
    plural, feminine plural (*pris, prise, pris, prises*); just one form for
    a participle that never changes (*été, pu*)."""
    v = _verb(infinitive)
    if v is None:
        return ()
    if len(v.pp) == 4 or not v.pp_agrees:
        return v.pp
    pp = v.pp[0]
    return (pp, pp + "e", pp if pp.endswith(("s", "x")) else pp + "s", pp + "es")


def present_participle(infinitive: str) -> Optional[str]:
    """*parlant, finissant, étant, ayant, sachant*."""
    v = _verb(infinitive)
    return v.ppr if v else None


@lru_cache(maxsize=4096)
def forms(infinitive: str) -> frozenset[str]:
    """Every form of the verb the tables know: the infinitive, all persons of
    every tense in :data:`TENSES`, both participles (with agreement) and the
    accepted other spellings (*paye*, *préfèrerai*, *connait*, *puis*).  Empty for a
    verb the tables can't conjugate."""
    v = _verb(infinitive)
    if v is None:
        return frozenset()
    out = {v.infinitive, *participle_forms(v.infinitive), *v.variants,
           *EXTRA_FORMS.get(v.infinitive, ())}
    if v.ppr:
        out.add(v.ppr)
    for tense in TENSES:
        out.update(f for f in (conjugate(v.infinitive, tense) or {}).values() if f)
    out |= {f.replace("î", "i") for f in out if "î" in f}      # 1990 spelling: connait, plait
    return frozenset(out)


def elides_before(infinitive: str) -> bool:
    """True when *je*, *me*, *te*, *se* elide before the verb's forms
    (*j'aime*, *je m'appelle*); not before an *h aspiré* (*je hais*)."""
    inf, _ = split_reflexive(infinitive)
    if not inf:
        return False
    if inf[0] == "h":
        return strip_marks(inf) not in H_ASPIRE_VERBS
    return inf[0] in _VOWELS


_REFLEXIVE_PRONOUNS = ("me", "te", "se", "nous", "vous", "se")


def with_pronoun(infinitive: str, person: str, form: str) -> str:
    """*form* with its subject pronoun (and reflexive pronoun for *se lever*),
    elided where French elides: *j'aime*, *je m'appelle*, *tu t'assieds*.
    The subject pronoun can elide only before the verb itself, and only *je*."""
    i = PERSONS.index(person)
    _, reflexive = split_reflexive(infinitive)
    vowel = elides_before(infinitive)
    if reflexive:
        refl = _REFLEXIVE_PRONOUNS[i]
        verb = (refl[0] + "'" + form) if vowel and refl in ("me", "te", "se") else f"{refl} {form}"
        return f"{person} {verb}"
    if person == "je" and vowel:
        return "j'" + form
    return f"{person} {form}"
