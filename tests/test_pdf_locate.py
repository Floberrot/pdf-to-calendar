"""Tests de locate.py sur des PDF synthétiques générés par reportlab (plan, section 13).

Aucun vrai PDF ici (interdits, CLAUDE.md) : tout est généré par le test.
"""

from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

from app.pdf.locate import LocateFailure, LocateResult, build_candidates, locate, normalize

PAGE_SIZE = landscape(A4)
LEFT = 50
RIGHT = PAGE_SIZE[0] - 50
ROW_HEIGHT = 30
DATE_GAP = 90
DEFAULT_DATES = ["Lun 15", "Mar 16", "Mer 17", "Jeu 18", "Ven 19"]
NAMES = ["DUPONT Jean", "MARTIN Sophie", "BERNARD Paul", "DUBOIS Marie", "THOMAS Luc"]


def _build_planning_pdf(
    path: Path,
    *,
    names: list[str],
    dates: list[str] = DEFAULT_DATES,
    draw_lines: bool = True,
    tall_row_index: int | None = None,
) -> None:
    c = canvas.Canvas(str(path), pagesize=PAGE_SIZE)
    top = PAGE_SIZE[1] - 60

    for i, date_text in enumerate(dates):
        c.drawString(LEFT + 120 + i * DATE_GAP, top, date_text)

    y = top - 15
    if draw_lines:
        c.line(LEFT, y, RIGHT, y)

    for index, name in enumerate(names):
        height = ROW_HEIGHT * 2 if index == tall_row_index else ROW_HEIGHT
        y -= height
        c.drawString(LEFT, y + height - 18, name)
        if draw_lines:
            c.line(LEFT, y, RIGHT, y)

    c.showPage()
    c.save()


def _build_pdf_with_empty_cell_after_name(path: Path) -> None:
    """Ligne « Jean DUPONT » suivie d'un « - » dans la première case (jour de
    repos), comme sur un vrai planning."""
    c = canvas.Canvas(str(path), pagesize=PAGE_SIZE)
    top = PAGE_SIZE[1] - 60
    for i, date_text in enumerate(DEFAULT_DATES):
        c.drawString(LEFT + 120 + i * DATE_GAP, top, date_text)
    y = top - 15
    c.line(LEFT, y, RIGHT, y)
    for name in ["MARTIN Sophie", "Jean DUPONT", "BERNARD Paul"]:
        y -= ROW_HEIGHT
        c.drawString(LEFT, y + 12, name)
        if name == "Jean DUPONT":
            c.drawString(LEFT + 120, y + 12, "-")
        c.line(LEFT, y, RIGHT, y)
    c.showPage()
    c.save()


def test_locate_finds_name_line_and_header(tmp_path):
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES)

    result = locate(str(pdf_path), candidates=["BERNARD PAUL", "BERNARD P", "BERNARD"])

    assert isinstance(result, LocateResult)
    assert result.matched_text.upper() == "BERNARD PAUL"
    (block,) = result.blocks
    assert block.orientation == "rows"
    assert block.line.top < block.line.bottom
    assert block.header.top < block.header.bottom
    assert block.header.bottom <= block.line.top
    assert block.line.x0 < block.line.x1


def test_locate_exposes_name_horizontal_bounds(tmp_path):
    """Position du nom dans la ligne (plan, section 10) : nécessaire pour le
    griser avant l'envoi au modèle (crop.py::redact_name)."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES)

    result = locate(str(pdf_path), candidates=["BERNARD PAUL"])

    assert isinstance(result, LocateResult)
    (block,) = result.blocks
    assert block.name.x0 < block.name.x1
    assert block.line.x0 <= block.name.x0
    assert block.name.x1 <= block.line.x1


def test_locate_person_spanning_two_row_heights(tmp_path):
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES, tall_row_index=2)

    result = locate(str(pdf_path), candidates=["BERNARD PAUL"])

    assert isinstance(result, LocateResult)
    assert result.blocks[0].line.height > ROW_HEIGHT * 1.5


def test_locate_two_homonyms_returns_ambiguous(tmp_path):
    pdf_path = tmp_path / "planning.pdf"
    names = ["DUPONT Jean", "MARTIN Sophie", "DUPONT Jean", "DUBOIS Marie"]
    _build_planning_pdf(pdf_path, names=names)

    result = locate(str(pdf_path), candidates=["DUPONT JEAN"])

    assert isinstance(result, LocateFailure)
    assert result.reason == "nom_homonyme"
    assert len(result.matches) == 2


def test_locate_table_without_lines_uses_the_blank_between_rows(tmp_path):
    """Sans traits, la ligne s'arrête au milieu du blanc qui la sépare des
    voisines (autrefois `pas_de_traits`, recadrage à la main obligatoire)."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES, draw_lines=False)

    result = locate(str(pdf_path), candidates=["BERNARD PAUL"])

    assert isinstance(result, LocateResult)
    (block,) = result.blocks
    # Ligne de base de « BERNARD Paul », comptée depuis le haut de la page
    # (police par défaut de reportlab : Helvetica 12).
    baseline = 60 + 15 + 3 * ROW_HEIGHT - 12
    assert block.line.top < baseline < block.line.bottom
    # « MARTIN Sophie » au-dessus et « DUBOIS Marie » en dessous restent dehors.
    assert block.line.top > baseline - ROW_HEIGHT + 0.21 * 12
    assert block.line.bottom < baseline + ROW_HEIGHT - 0.79 * 12


def test_locate_name_not_found(tmp_path):
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES)

    result = locate(str(pdf_path), candidates=["INCONNU PERSONNE"])

    assert isinstance(result, LocateFailure)
    assert result.reason == "nom_introuvable"


def test_locate_scanned_pdf_has_no_text(tmp_path):
    pdf_path = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=PAGE_SIZE)
    c.line(50, 50, 200, 200)  # dessin sans texte : simule un scan
    c.showPage()
    c.save()

    result = locate(str(pdf_path), candidates=["BERNARD PAUL"])

    assert isinstance(result, LocateFailure)
    assert result.reason == "pdf_scanne"


def test_locate_handles_full_day_month_year_dates(tmp_path):
    """Format réel observé : 'lundi 14 septembre 2026' (jour + numéro + mois
    complet + année, 4 mots) plutôt que l'abrégé 'Lun 15' du plan."""
    pdf_path = tmp_path / "planning.pdf"
    dates = [
        "lundi 14 septembre 2026",
        "mardi 15 septembre 2026",
        "mercredi 16 septembre 2026",
    ]
    c = canvas.Canvas(str(pdf_path), pagesize=PAGE_SIZE)
    top = PAGE_SIZE[1] - 60
    for i, date_text in enumerate(dates):
        c.drawString(LEFT + i * 220, top, date_text)
    y = top - 15
    c.line(LEFT, y, RIGHT, y)
    for name in NAMES:
        y -= ROW_HEIGHT
        c.drawString(LEFT, y + 12, name)
        c.line(LEFT, y, RIGHT, y)
    c.showPage()
    c.save()

    result = locate(str(pdf_path), candidates=["BERNARD PAUL"])

    assert isinstance(result, LocateResult)
    assert result.blocks[0].header.height > 0


def test_locate_finds_two_word_name_despite_small_vertical_offset(tmp_path):
    """PDF réel (retour utilisateur) : prénom et nom de famille pas toujours
    à l'exacte même hauteur (ex. nom de famille dans une police différente
    pour le distinguer visuellement) — un léger décalage ne doit pas
    empêcher `_group_lines` de les traiter comme une seule ligne, sans quoi
    aucun candidat à deux mots ne peut plus jamais matcher. Les fixtures
    `NAMES` ci-dessus dessinent tout le nom en un seul `drawString`, donc un
    même « top » pour tous les mots : elles ne pouvaient pas révéler ce cas."""
    pdf_path = tmp_path / "planning.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=PAGE_SIZE)
    top = PAGE_SIZE[1] - 60
    for i, date_text in enumerate(DEFAULT_DATES):
        c.drawString(LEFT + 120 + i * DATE_GAP, top, date_text)
    y = top - 15
    c.line(LEFT, y, RIGHT, y)
    y -= ROW_HEIGHT
    c.drawString(LEFT, y + 12, "Jean")
    c.drawString(LEFT + 45, y + 12 - 3.5, "DUPONT")
    c.line(LEFT, y, RIGHT, y)
    c.showPage()
    c.save()

    candidates = build_candidates(pdf_name="Jean DUPONT", family_name="", given_name="")
    result = locate(str(pdf_path), candidates=candidates)

    assert isinstance(result, LocateResult)
    assert result.matched_text.upper() == "JEAN DUPONT"


def test_locate_ignores_punctuation_only_cell_after_name(tmp_path):
    """Retour utilisateur : « jean » seul marchait, « Jean DUPONT » jamais.
    Cause : le « - » de la case vide qui suit le nom entrait dans une fenêtre
    de trois mots, « Jean DUPONT - » se normalise comme « Jean DUPONT », et
    une seule personne passait pour un homonyme (`nom_homonyme`)."""
    pdf_path = tmp_path / "planning.pdf"
    _build_pdf_with_empty_cell_after_name(pdf_path)

    candidates = build_candidates(pdf_name="Jean DUPONT", family_name="", given_name="")
    result = locate(str(pdf_path), candidates=candidates)

    assert isinstance(result, LocateResult)
    assert result.matched_text == "Jean DUPONT"


def test_locate_family_name_next_to_empty_cell_is_not_a_false_homonym(tmp_path):
    """Même cause, un seul mot : « DUPONT » et « DUPONT - » comptaient pour
    deux lignes — c'est pourquoi le nom de famille seul échouait aussi, alors
    que le prénom (rien de vide à sa droite) passait."""
    pdf_path = tmp_path / "planning.pdf"
    _build_pdf_with_empty_cell_after_name(pdf_path)

    result = locate(str(pdf_path), candidates=["DUPONT"])

    assert isinstance(result, LocateResult)
    assert result.matched_text == "DUPONT"


def test_locate_falls_back_to_the_readable_word_when_the_other_is_not(tmp_path):
    """Nom de famille illisible pour pdfplumber (police sans table Unicode,
    texte vectorisé...) : « Jean DUPONT » ne peut pas matcher en entier, mais
    « Jean » seul désigne une seule ligne — on la prend, en gardant le nom
    complet tapé comme `candidate_used` (c'est lui qui est enregistré)."""
    pdf_path = tmp_path / "planning.pdf"
    names = ["MARTIN Sophie", "Jean (cid:36)(cid:52)", "BERNARD Paul"]
    _build_planning_pdf(pdf_path, names=names)

    result = locate(
        str(pdf_path),
        candidates=build_candidates(pdf_name="Jean DUPONT", family_name="", given_name=""),
        fallback_words=["Jean", "DUPONT"],
    )

    assert isinstance(result, LocateResult)
    assert result.matched_text == "Jean"
    assert result.candidate_used == "Jean DUPONT"


def test_locate_word_fallback_refuses_words_found_on_two_different_lines(tmp_path):
    """Garde-fou du repli mot par mot (risque n°1) : « Jean » sur une ligne,
    « DUPONT » sur une autre, ce sont peut-être deux personnes — on ne
    tranche pas."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=["Jean MARTIN", "Pierre DUPONT", "BERNARD Paul"])

    result = locate(
        str(pdf_path),
        candidates=build_candidates(pdf_name="Jean DUPONT", family_name="", given_name=""),
        fallback_words=["Jean", "DUPONT"],
    )

    assert isinstance(result, LocateFailure)
    assert result.reason == "nom_homonyme"
    # Le texte entier des deux cases, pour que la personne reconnaisse la sienne.
    assert set(result.matches) == {"Jean MARTIN", "Pierre DUPONT"}


def test_locate_word_fallback_prefers_the_line_matching_most_words(tmp_path):
    """Deux « Jean », mais un seul sur la même ligne qu'un « DUPONT » : les
    mots se départagent entre eux (ici séparés par un jeton, donc hors de
    portée du match exact), et la zone du nom couvre les deux mots."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=["Jean MARTIN", "Jean X DUPONT", "BERNARD Paul"])

    result = locate(
        str(pdf_path),
        candidates=build_candidates(pdf_name="Jean DUPONT", family_name="", given_name=""),
        fallback_words=["Jean", "DUPONT"],
    )

    assert isinstance(result, LocateResult)
    assert result.matched_text == "Jean DUPONT"
    assert result.blocks[0].name.width > 0


def test_locate_google_names_never_fall_back_to_given_name_alone(tmp_path):
    """La détection automatique (compte Google) garde sa propre cascade, qui
    ne cherche jamais le prénom seul (risque n°1) : sans `fallback_words`,
    pas de repli mot par mot."""
    pdf_path = tmp_path / "planning.pdf"
    names = ["MARTIN Sophie", "Jean (cid:36)(cid:52)", "BERNARD Paul"]
    _build_planning_pdf(pdf_path, names=names)

    candidates = build_candidates(pdf_name=None, family_name="DUPONT", given_name="Jean")
    result = locate(str(pdf_path), candidates=candidates)

    assert isinstance(result, LocateFailure)
    assert result.reason == "nom_introuvable"


def test_locate_few_dates_falls_back(tmp_path):
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES, dates=["Lun 15", "Mar 16"])

    result = locate(str(pdf_path), candidates=["BERNARD PAUL"])

    assert isinstance(result, LocateFailure)
    assert result.reason == "pas_de_dates"


def test_build_candidates_order_and_dedup():
    candidates = build_candidates(pdf_name=None, family_name="Dupont", given_name="Jean")
    assert candidates == ["Dupont Jean", "Jean Dupont", "Dupont J", "J Dupont", "Dupont"]


def test_build_candidates_pdf_name_ignores_google_names():
    candidates = build_candidates(pdf_name="Dupont Jean", family_name="Autre", given_name="Nom")
    assert candidates[0] == "Dupont Jean"


def test_build_candidates_pdf_name_tries_both_word_orders():
    """Retour utilisateur : "NOM Prénom" enregistré dans /account ne
    fonctionnait pas quand le planning écrit "Prénom NOM"."""
    candidates = build_candidates(pdf_name="Dupont Jean", family_name="", given_name="")
    assert candidates == ["Dupont Jean", "Jean Dupont"]


def test_build_candidates_pdf_name_single_word_not_reordered():
    candidates = build_candidates(pdf_name="Dupont", family_name="", given_name="")
    assert candidates == ["Dupont"]


def test_build_candidates_no_given_name():
    candidates = build_candidates(pdf_name=None, family_name="Dupont", given_name="")
    assert candidates == ["Dupont"]


def test_build_candidates_no_family_name_returns_empty():
    """Sans nom de famille, aucun candidat : chercher le seul prénom
    risquerait de matcher un homonyme de prénom (risque n°1 du plan)."""
    candidates = build_candidates(pdf_name=None, family_name="", given_name="Florian")
    assert candidates == []


def test_locate_succeeds_when_pdf_name_order_is_reversed_from_pdf(tmp_path):
    """Retour utilisateur : « Paul BERNARD » enregistré dans /account doit
    quand même matcher un planning qui écrit « BERNARD Paul »."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=NAMES)

    candidates = build_candidates(pdf_name="Paul BERNARD", family_name="", given_name="")
    result = locate(str(pdf_path), candidates=candidates)

    assert isinstance(result, LocateResult)
    assert result.matched_text.upper() == "BERNARD PAUL"


def test_locate_without_family_name_never_matches_first_name_homonym(tmp_path):
    """Deux personnes prénommées Florian dans le PDF : sans nom de famille,
    ne doit jamais en choisir un au hasard (risque n°1 du plan)."""
    pdf_path = tmp_path / "planning.pdf"
    names = ["MARTIN Florian", "DUPONT Florian", "BERNARD Paul"]
    _build_planning_pdf(pdf_path, names=names)

    candidates = build_candidates(pdf_name=None, family_name="", given_name="Florian")
    result = locate(str(pdf_path), candidates=candidates)

    assert isinstance(result, LocateFailure)
    assert result.reason == "nom_introuvable"


def test_build_candidates_long_pdf_name_tries_rotations():
    """« Marie de la Fontaine » tapé, « DE LA FONTAINE Marie » sur le planning."""
    candidates = build_candidates(pdf_name="Marie de la Fontaine", family_name="", given_name="")
    assert candidates == [
        "Marie de la Fontaine",
        "Fontaine Marie de la",
        "de la Fontaine Marie",
    ]


def test_locate_matches_words_glued_together_by_pdfplumber(tmp_path):
    """Nom et prénom dessinés chacun de leur côté, sans caractère espace
    entre eux : pdfplumber les colle en un seul mot (« DUPONTJean »), qui
    doit quand même correspondre à « Jean DUPONT » tapé."""
    pdf_path = tmp_path / "planning.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=PAGE_SIZE)
    top = PAGE_SIZE[1] - 60
    for i, date_text in enumerate(DEFAULT_DATES):
        c.drawString(LEFT + 120 + i * DATE_GAP, top, date_text)
    y = top - 15
    c.line(LEFT, y, RIGHT, y)
    y -= ROW_HEIGHT
    c.drawString(LEFT, y + 12, "DUPONT")
    c.drawString(LEFT + c.stringWidth("DUPONT") + 1, y + 12, "Jean")
    c.line(LEFT, y, RIGHT, y)
    c.showPage()
    c.save()

    candidates = build_candidates(pdf_name="Jean DUPONT", family_name="", given_name="")
    result = locate(str(pdf_path), candidates=candidates)

    assert isinstance(result, LocateResult)
    assert result.matched_text == "DUPONTJean"


def _build_tight_planning_pdf(path: Path, rows: list[tuple[str, str]], *, row_gap: float) -> None:
    """Tableau serré, sans aucun trait : une espace entre le nom et la
    première case d'horaires, `row_gap` points entre deux lignes."""
    c = canvas.Canvas(str(path), pagesize=PAGE_SIZE)
    c.setFont("Helvetica", 9)
    top = PAGE_SIZE[1] - 60
    c.drawString(LEFT, top, "Nom Lun 15 Mar 16 Mer 17 Jeu 18 Ven 19")
    y = top - 9 - row_gap
    for name, cells in rows:
        c.drawString(LEFT, y, f"{name} {cells}")
        y -= 9 + row_gap
    c.showPage()
    c.save()


def _words_inside(pdf_path: Path, rect) -> set[str]:
    import pdfplumber

    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[0]
        bbox = (rect.x0, rect.top, rect.x1, rect.bottom)
        return {w["text"] for w in page.crop(bbox).extract_words()}


def test_first_name_only_never_takes_the_next_hours_cell_as_the_name(tmp_path):
    """La case du nom s'élargit aux mots collés par une espace (« DUPONT »
    pour « Jean » tapé seul), mais jamais à un mot avec un chiffre : la case
    d'horaires voisine serait grisée avant l'envoi au modèle."""
    pdf_path = tmp_path / "planning.pdf"
    _build_tight_planning_pdf(
        pdf_path, [("DUPONT Jean", "7h-15h 7h-15h 7h-15h 7h-15h 7h-15h")], row_gap=12
    )

    result = locate(str(pdf_path), candidates=["Jean"])

    assert isinstance(result, LocateResult)
    assert result.name_text == "DUPONT Jean"
    name_zone = _words_inside(pdf_path, result.blocks[0].name)
    assert {"DUPONT", "Jean"} <= name_zone
    assert "7h-15h" not in name_zone


def test_first_name_only_in_tight_rows_without_rules_keeps_neighbours_out(tmp_path):
    """Lignes serrées sans traits : la ligne voisine, qui a ses propres
    horaires, n'est jamais prise pour la suite du nom."""
    pdf_path = tmp_path / "planning.pdf"
    _build_tight_planning_pdf(
        pdf_path,
        [
            ("MARTIN Sophie", "8h-16h 8h-16h 8h-16h 8h-16h 8h-16h"),
            ("DUPONT Jean", "7h-15h 7h-15h 7h-15h 7h-15h 7h-15h"),
            ("BERNARD Paul", "9h-17h 9h-17h 9h-17h 9h-17h 9h-17h"),
        ],
        row_gap=2,
    )

    result = locate(str(pdf_path), candidates=["Jean"])

    assert isinstance(result, LocateResult)
    line = _words_inside(pdf_path, result.blocks[0].line)
    assert "7h-15h" in line
    assert not {"8h-16h", "9h-17h", "MARTIN", "BERNARD"} & line


def test_word_fallback_never_merges_two_people_of_a_columns_planning(tmp_path):
    """Retour utilisateur : « ça prend mon nom et celui d'un autre ». Noms en
    colonnes, tous sur la même ligne : « Jean » (Jean MARTIN) et « DUPONT »
    (Pierre DUPONT) passaient pour une seule personne, et la découpe prenait
    les deux colonnes. Ce sont deux cases : on ne tranche pas."""
    from tests.plannings import Grid, draw_planning, hours, jour, week

    names = ["Jean MARTIN", "Pierre DUPONT", "BERNARD Paul"]
    people = tuple((name, hours(i, 7)) for i, name in enumerate(names))
    dates = week(lambda d: f"{jour(d)} {d.day}")
    pdf_path = tmp_path / "planning.pdf"
    draw_planning(pdf_path, [[Grid(dates=dates, people=people, orientation="columns")]])

    result = locate(
        str(pdf_path),
        candidates=build_candidates(pdf_name="Jean DUPONT", family_name="", given_name=""),
        fallback_words=["Jean", "DUPONT"],
    )

    assert isinstance(result, LocateFailure)
    assert result.reason == "nom_homonyme"
    assert set(result.matches) == {"Jean MARTIN", "Pierre DUPONT"}


def test_word_fallback_finds_a_compound_family_name(tmp_path):
    """« Jean DUPONT » tapé, « DUPONT-MARTIN Jean » sur le planning : le nom
    composé n'est pas le même mot, mais il contient « DUPONT »."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=["MARTIN Sophie", "DUPONT-MARTIN Jean", "BERNARD Paul"])

    result = locate(
        str(pdf_path),
        candidates=build_candidates(pdf_name="Jean DUPONT", family_name="", given_name=""),
        fallback_words=["Jean", "DUPONT"],
    )

    assert isinstance(result, LocateResult)
    assert result.name_text == "DUPONT-MARTIN Jean"


def test_locate_matches_a_letter_spaced_name(tmp_path):
    """Nom aux lettres espacées (mise en forme courante des en-têtes) :
    pdfplumber en fait un mot par lettre, bien plus que l'ancienne limite de
    mots par fenêtre."""
    pdf_path = tmp_path / "planning.pdf"
    _build_planning_pdf(pdf_path, names=["MARTIN Sophie", "D U P O N T  J e a n", "BERNARD Paul"])

    result = locate(str(pdf_path), candidates=["DUPONT Jean"])

    assert isinstance(result, LocateResult)
    assert normalize(result.name_text).replace(" ", "") == "DUPONTJEAN"
