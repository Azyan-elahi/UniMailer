from parser import fallback_university_name, parse_input

def test_fallback_from_email_domain():
    assert fallback_university_name("admissions@uni-trier.de") == "Uni Trier University"
    assert fallback_university_name("person@gmail.com") == "your university"

def test_csv_parse_deduplicates_and_uses_name(tmp_path):
    source = tmp_path / "contacts.csv"
    source.write_text("email,university\ninfo@example.edu,Example University\nINFO@example.edu,Duplicate\nbad-address,Nowhere\n", encoding="utf-8")
    result = parse_input(source)
    assert len(result.recipients) == 1
    assert result.recipients[0].university_name == "Example University"
    assert result.duplicates == 1
    assert result.invalid == ["bad-address"]
