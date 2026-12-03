"""Browser-free parsing of the person's posts tab and comment validation."""

from linkedin_mcp_server.linkedin.post_comments import (
    MAX_COMMENT_CHARS,
    invalid_comment_reason,
    parse_post_block,
    relative_age_days,
)


def test_relative_stamps_in_spanish_and_english():
    assert relative_age_days("2 sem") == 14
    assert relative_age_days("2 semanas") == 14
    assert relative_age_days("3 d") == 3
    assert relative_age_days("4 meses") == 120
    assert relative_age_days("1 año") == 365
    assert relative_age_days("5 h") < 1
    assert relative_age_days("3w") == 21
    assert relative_age_days("hoy") is None


def test_post_block_keeps_body_and_drops_chrome():
    parsed = parse_post_block(
        "Publicación en el feed\nGerard Espinagosa\n • 1er\nDirector General\n2 semanas • \n"
        "En Miralcamp los frutales siguen dando pera.\n\nSumar, no sustituir.\n… más\n4\nComentar"
    )
    assert parsed["author"] == "Gerard Espinagosa"
    assert parsed["posted"] == "2 semanas"
    assert parsed["age_days"] == 14
    assert (
        parsed["text"]
        == "En Miralcamp los frutales siguen dando pera.\nSumar, no sustituir."
    )


def test_plain_repost_is_flagged_and_keeps_the_original_author():
    parsed = parse_post_block(
        "Publicación en el feed\nAngel Viñas han compartido esto\nIPF · Foamledge\n1 semana • \n"
        "A phone is less than 1 cm thick.\n… más\n53\nComentar"
    )
    assert parsed["repost"] is True
    assert parsed["author"] == "IPF · Foamledge"
    assert parsed["age_days"] == 7
    assert parsed["text"] == "A phone is less than 1 cm thick."
    assert parse_post_block("Feed post\nAna Ruiz reposted this\nAcme\n3d • \nHello")["repost"] is True


def test_own_post_is_not_a_repost():
    parsed = parse_post_block("Publicación en el feed\nAna Ruiz\n • 2º\nCEO\n3 d • \nHe compartido esto con mi equipo.")
    assert parsed["repost"] is False
    assert parsed["author"] == "Ana Ruiz"


def test_comment_validation():
    assert invalid_comment_reason("  ") is not None
    assert invalid_comment_reason("x" * (MAX_COMMENT_CHARS + 1)) is not None
    assert invalid_comment_reason("tab\there") is not None
    assert invalid_comment_reason("Dos líneas\nbien") is None
