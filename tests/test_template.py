from mail_merge.template import (
    NOT_IN_BCC,
    UNKNOWN_COLUMN,
    build_greeting,
    fill,
    load_template,
    placeholder_problems,
    placeholders,
)

FALLBACK = "Sehr geehrte Damen und Herren,"


def test_txt_and_docx_give_the_same_text(workdir):
    txt = load_template(workdir / "template.txt")
    docx = load_template(workdir / "template.docx")
    assert docx.strip() == txt.strip()


def test_placeholders(workdir):
    text = load_template(workdir / "template.txt")
    assert placeholders(text) == {"greeting", "Firma"}
    assert placeholders("{ Name } and {Firma}") == {"Name", "Firma"}


def test_fill():
    assert fill("Hallo {Name} von { Firma }", {"Name": "Anna", "Firma": "X"}) == "Hallo Anna von X"


def test_greeting_with_name():
    assert build_greeting("Guten Tag {Name},", FALLBACK, {"Name": "Anna Schmidt"}) == (
        "Guten Tag Anna Schmidt,"
    )


def test_greeting_falls_back_when_value_is_empty():
    assert build_greeting("Guten Tag {Name},", FALLBACK, {"Name": ""}) == FALLBACK


def test_greeting_falls_back_without_pattern():
    assert build_greeting("", FALLBACK, {"Name": "Anna"}) == FALLBACK


COLUMNS = ["E-Mail", "Name", "Firma"]


def test_no_problems_when_every_placeholder_has_a_column():
    text = "{greeting}\nEinladung für {Firma}"
    assert placeholder_problems(text, COLUMNS, "individual", "Guten Tag {Name},") == {}


def test_unknown_placeholder_in_text():
    assert placeholder_problems("für {Firm}", COLUMNS, "individual") == {"Firm": UNKNOWN_COLUMN}


def test_greeting_pattern_needs_its_column():
    problems = placeholder_problems("{greeting}", ["E-Mail"], "individual", "Guten Tag {Name},")
    assert problems == {"Name": UNKNOWN_COLUMN}


def test_bcc_allows_only_greeting():
    text = "{greeting}\nfür {Firma} und {Firm}"
    assert placeholder_problems(text, COLUMNS, "bcc", "Guten Tag {Name},") == {
        "Firma": NOT_IN_BCC,
        "Firm": NOT_IN_BCC,
    }
