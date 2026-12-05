"""French verb tables (part of issue #110), checked against known forms."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import fr_verbs as v

# (infinitive, tense, "je|tu|il|nous|vous|ils") from a standard conjugation reference.
KNOWN = """
parler      present       parle|parles|parle|parlons|parlez|parlent
parler      imparfait     parlais|parlais|parlait|parlions|parliez|parlaient
parler      futur         parlerai|parleras|parlera|parlerons|parlerez|parleront
parler      conditionnel  parlerais|parlerais|parlerait|parlerions|parleriez|parleraient
aimer       present       aime|aimes|aime|aimons|aimez|aiment
commencer   present       commence|commences|commence|commençons|commencez|commencent
commencer   imparfait     commençais|commençais|commençait|commencions|commenciez|commençaient
manger      present       mange|manges|mange|mangeons|mangez|mangent
manger      imparfait     mangeais|mangeais|mangeait|mangions|mangiez|mangeaient
lever       present       lève|lèves|lève|levons|levez|lèvent
lever       futur         lèverai|lèveras|lèvera|lèverons|lèverez|lèveront
acheter     present       achète|achètes|achète|achetons|achetez|achètent
mener       present       mène|mènes|mène|menons|menez|mènent
appeler     present       appelle|appelles|appelle|appelons|appelez|appellent
appeler     futur         appellerai|appelleras|appellera|appellerons|appellerez|appelleront
jeter       present       jette|jettes|jette|jetons|jetez|jettent
geler       present       gèle|gèles|gèle|gelons|gelez|gèlent
préférer    present       préfère|préfères|préfère|préférons|préférez|préfèrent
préférer    futur         préférerai|préféreras|préférera|préférerons|préférerez|préféreront
espérer     present       espère|espères|espère|espérons|espérez|espèrent
protéger    present       protège|protèges|protège|protégeons|protégez|protègent
nettoyer    present       nettoie|nettoies|nettoie|nettoyons|nettoyez|nettoient
nettoyer    futur         nettoierai|nettoieras|nettoiera|nettoierons|nettoierez|nettoieront
essuyer     present       essuie|essuies|essuie|essuyons|essuyez|essuient
payer       present       paie|paies|paie|payons|payez|paient
envoyer     present       envoie|envoies|envoie|envoyons|envoyez|envoient
envoyer     futur         enverrai|enverras|enverra|enverrons|enverrez|enverront
créer       present       crée|crées|crée|créons|créez|créent
étudier     imparfait     étudiais|étudiais|étudiait|étudiions|étudiiez|étudiaient
finir       present       finis|finis|finit|finissons|finissez|finissent
finir       imparfait     finissais|finissais|finissait|finissions|finissiez|finissaient
choisir     futur         choisirai|choisiras|choisira|choisirons|choisirez|choisiront
réussir     present       réussis|réussis|réussit|réussissons|réussissez|réussissent
vendre      present       vends|vends|vend|vendons|vendez|vendent
attendre    futur         attendrai|attendras|attendra|attendrons|attendrez|attendront
répondre    imparfait     répondais|répondais|répondait|répondions|répondiez|répondaient
être        present       suis|es|est|sommes|êtes|sont
être        imparfait     étais|étais|était|étions|étiez|étaient
être        futur         serai|seras|sera|serons|serez|seront
avoir       present       ai|as|a|avons|avez|ont
avoir       futur         aurai|auras|aura|aurons|aurez|auront
aller       present       vais|vas|va|allons|allez|vont
aller       futur         irai|iras|ira|irons|irez|iront
faire       present       fais|fais|fait|faisons|faites|font
faire       futur         ferai|feras|fera|ferons|ferez|feront
pouvoir     present       peux|peux|peut|pouvons|pouvez|peuvent
pouvoir     futur         pourrai|pourras|pourra|pourrons|pourrez|pourront
vouloir     present       veux|veux|veut|voulons|voulez|veulent
vouloir     conditionnel  voudrais|voudrais|voudrait|voudrions|voudriez|voudraient
savoir      present       sais|sais|sait|savons|savez|savent
savoir      futur         saurai|sauras|saura|saurons|saurez|sauront
devoir      present       dois|dois|doit|devons|devez|doivent
recevoir    present       reçois|reçois|reçoit|recevons|recevez|reçoivent
apercevoir  futur         apercevrai|apercevras|apercevra|apercevrons|apercevrez|apercevront
voir        present       vois|vois|voit|voyons|voyez|voient
voir        futur         verrai|verras|verra|verrons|verrez|verront
voir        imparfait     voyais|voyais|voyait|voyions|voyiez|voyaient
prévoir     futur         prévoirai|prévoiras|prévoira|prévoirons|prévoirez|prévoiront
valoir      present       vaux|vaux|vaut|valons|valez|valent
venir       present       viens|viens|vient|venons|venez|viennent
venir       futur         viendrai|viendras|viendra|viendrons|viendrez|viendront
devenir     present       deviens|deviens|devient|devenons|devenez|deviennent
tenir       present       tiens|tiens|tient|tenons|tenez|tiennent
obtenir     conditionnel  obtiendrais|obtiendrais|obtiendrait|obtiendrions|obtiendriez|obtiendraient
prendre     present       prends|prends|prend|prenons|prenez|prennent
comprendre  imparfait     comprenais|comprenais|comprenait|comprenions|compreniez|comprenaient
apprendre   present       apprends|apprends|apprend|apprenons|apprenez|apprennent
mettre      present       mets|mets|met|mettons|mettez|mettent
permettre   futur         permettrai|permettras|permettra|permettrons|permettrez|permettront
battre      present       bats|bats|bat|battons|battez|battent
partir      present       pars|pars|part|partons|partez|partent
sortir      present       sors|sors|sort|sortons|sortez|sortent
sentir      present       sens|sens|sent|sentons|sentez|sentent
dormir      present       dors|dors|dort|dormons|dormez|dorment
servir      present       sers|sers|sert|servons|servez|servent
ouvrir      present       ouvre|ouvres|ouvre|ouvrons|ouvrez|ouvrent
offrir      futur         offrirai|offriras|offrira|offrirons|offrirez|offriront
cueillir    futur         cueillerai|cueilleras|cueillera|cueillerons|cueillerez|cueilleront
courir      present       cours|cours|court|courons|courez|courent
courir      futur         courrai|courras|courra|courrons|courrez|courront
mourir      present       meurs|meurs|meurt|mourons|mourez|meurent
acquérir    present       acquiers|acquiers|acquiert|acquérons|acquérez|acquièrent
fuir        present       fuis|fuis|fuit|fuyons|fuyez|fuient
haïr        present       hais|hais|hait|haïssons|haïssez|haïssent
connaître   present       connais|connais|connaît|connaissons|connaissez|connaissent
paraître    imparfait     paraissais|paraissais|paraissait|paraissions|paraissiez|paraissaient
naître      present       nais|nais|naît|naissons|naissez|naissent
conduire    present       conduis|conduis|conduit|conduisons|conduisez|conduisent
construire  imparfait     construisais|construisais|construisait|construisions|construisiez|construisaient
craindre    present       crains|crains|craint|craignons|craignez|craignent
peindre     present       peins|peins|peint|peignons|peignez|peignent
joindre     present       joins|joins|joint|joignons|joignez|joignent
écrire      present       écris|écris|écrit|écrivons|écrivez|écrivent
décrire     imparfait     décrivais|décrivais|décrivait|décrivions|décriviez|décrivaient
dire        present       dis|dis|dit|disons|dites|disent
interdire   present       interdis|interdis|interdit|interdisons|interdisez|interdisent
lire        present       lis|lis|lit|lisons|lisez|lisent
rire        present       ris|ris|rit|rions|riez|rient
rire        imparfait     riais|riais|riait|riions|riiez|riaient
suivre      present       suis|suis|suit|suivons|suivez|suivent
vivre       present       vis|vis|vit|vivons|vivez|vivent
croire      present       crois|crois|croit|croyons|croyez|croient
croire      imparfait     croyais|croyais|croyait|croyions|croyiez|croyaient
boire       present       bois|bois|boit|buvons|buvez|boivent
plaire      present       plais|plais|plaît|plaisons|plaisez|plaisent
taire       present       tais|tais|tait|taisons|taisez|taisent
conclure    present       conclus|conclus|conclut|concluons|concluez|concluent
résoudre    present       résous|résous|résout|résolvons|résolvez|résolvent
rompre      present       romps|romps|rompt|rompons|rompez|rompent
vaincre     present       vaincs|vaincs|vainc|vainquons|vainquez|vainquent
asseoir     present       assieds|assieds|assied|asseyons|asseyez|asseyent
asseoir     futur         assiérai|assiéras|assiéra|assiérons|assiérez|assiéront
"""

CASES = [tuple(line.split()) for line in KNOWN.strip().splitlines()]


@pytest.mark.parametrize("inf, tense, expected", CASES, ids=[f"{c[0]}-{c[1]}" for c in CASES])
def test_known_forms(inf, tense, expected):
    assert list(v.conjugate(inf, tense).values()) == expected.split("|")


@pytest.mark.parametrize("inf, pp", [
    ("parler", "parlé"), ("finir", "fini"), ("vendre", "vendu"), ("être", "été"), ("avoir", "eu"),
    ("faire", "fait"), ("prendre", "pris"), ("mettre", "mis"), ("venir", "venu"), ("voir", "vu"),
    ("recevoir", "reçu"), ("devoir", "dû"), ("pouvoir", "pu"), ("vouloir", "voulu"), ("savoir", "su"),
    ("ouvrir", "ouvert"), ("offrir", "offert"), ("mourir", "mort"), ("naître", "né"), ("vivre", "vécu"),
    ("connaître", "connu"), ("conduire", "conduit"), ("craindre", "craint"), ("écrire", "écrit"),
    ("dire", "dit"), ("lire", "lu"), ("boire", "bu"), ("croire", "cru"), ("acquérir", "acquis"),
    ("asseoir", "assis"), ("résoudre", "résolu"), ("falloir", "fallu"), ("pleuvoir", "plu"),
    ("rire", "ri"), ("suivre", "suivi"), ("partir", "parti"), ("courir", "couru"), ("aller", "allé"),
])
def test_past_participle(inf, pp):
    assert v.participle(inf) == pp


def test_participle_agreement():
    assert v.participle_forms("prendre") == ("pris", "prise", "pris", "prises")
    assert v.participle_forms("parler") == ("parlé", "parlée", "parlés", "parlées")
    assert v.participle_forms("devoir") == ("dû", "due", "dus", "dues")
    assert v.participle_forms("être") == ("été",) and v.participle_forms("pouvoir") == ("pu",)


@pytest.mark.parametrize("inf, ppr", [
    ("parler", "parlant"), ("finir", "finissant"), ("être", "étant"), ("avoir", "ayant"),
    ("savoir", "sachant"), ("faire", "faisant"), ("commencer", "commençant"), ("manger", "mangeant"),
    ("craindre", "craignant"), ("voir", "voyant"),
])
def test_present_participle(inf, ppr):
    assert v.present_participle(inf) == ppr


def test_defective_verbs_have_only_their_persons():
    assert v.conjugate("falloir") == {"je": None, "tu": None, "il": "faut", "nous": None,
                                      "vous": None, "ils": None}
    assert v.conjugate("falloir", "imparfait")["il"] == "fallait"
    assert v.conjugate("falloir", "futur")["il"] == "faudra"
    assert v.conjugate("pleuvoir", "present")["ils"] == "pleuvent"
    assert v.present_participle("falloir") is None


def test_families_and_unlisted_compounds():
    assert v.pattern("obtenir") == "venir" and v.pattern("comprendre") == "prendre"
    assert v.conjugate("redevenir")["ils"] == "redeviennent"          # not listed, same family
    assert v.conjugate("retranscrire")["nous"] == "retranscrivons"
    assert v.conjugate("satisfaire")["vous"] == "satisfaites"


def test_regular_patterns_and_unknown_verbs():
    assert (v.pattern("parler"), v.pattern("finir"), v.pattern("vendre")) == ("-er", "-ir", "-re")
    assert not v.is_irregular("parler") and v.is_irregular("aller")
    for unknown in ("coudre", "moudre", "émouvoir", "clore", "", "pomme", "123"):
        assert v.conjugate(unknown) is None and v.forms(unknown) == frozenset()
    assert v.is_known("bénir") and v.conjugate("bénir")["nous"] == "bénissons"   # not like venir
    with pytest.raises(ValueError):
        v.conjugate("parler", "passé simple")


def test_about_a_hundred_irregular_verbs():
    assert len(v.IRREGULAR) >= 100
    for inf in v.IRREGULAR:
        present = v.conjugate(inf)
        assert present is not None and present["il"], inf
        assert v.participle(inf), inf
        if inf not in ("falloir", "pleuvoir"):
            assert all(present.values()), inf
            assert all(v.conjugate(inf, t)["nous"] for t in v.TENSES), inf


def test_reflexive_verbs():
    assert v.split_reflexive("se lever") == ("lever", True)
    assert v.split_reflexive("s’asseoir") == ("asseoir", True)
    assert v.split_reflexive("Parler") == ("parler", False)
    assert v.conjugate("se lever") == v.conjugate("lever")
    assert v.conjugate("s'asseoir")["je"] == "assieds"


@pytest.mark.parametrize("inf, person, form, expected", [
    ("aimer", "je", "aime", "j'aime"),
    ("habiter", "je", "habite", "j'habite"),
    ("haïr", "je", "hais", "je hais"),
    ("hurler", "je", "hurle", "je hurle"),
    ("parler", "je", "parle", "je parle"),
    ("aimer", "tu", "aimes", "tu aimes"),
    ("s'appeler", "je", "appelle", "je m'appelle"),
    ("s'asseoir", "tu", "assieds", "tu t'assieds"),
    ("se lever", "nous", "levons", "nous nous levons"),
    ("se lever", "il", "lève", "il se lève"),
    ("s'habiller", "ils", "habillent", "ils s'habillent"),
])
def test_pronoun_elision(inf, person, form, expected):
    assert v.with_pronoun(inf, person, form) == expected


def test_forms_cover_every_tense_and_accepted_spellings():
    f = v.forms("prendre")
    assert {"prendre", "prends", "prenait", "prendrons", "prendraient", "pris", "prises", "prenant"} <= f
    assert {"paie", "paye", "paierai", "payerai"} <= v.forms("payer")
    assert {"préférerai", "préfèrerai"} <= v.forms("préférer")
    assert {"connaît", "connait", "plaît", "plait"} <= v.forms("connaître") | v.forms("plaire")
    assert "puis" in v.forms("pouvoir")
    assert "parles" not in v.forms("finir")
    assert v.forms("se lever") == v.forms("lever")
