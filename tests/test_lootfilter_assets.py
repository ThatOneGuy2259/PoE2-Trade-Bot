from poe2bot.lootfilter.assets import load_donor_text, mp3_paths


def test_donor_text_loads_with_all_sound_lines():
    text = load_donor_text()
    assert text.count("CustomAlertSound") == 22
    assert text.startswith("#")   # NeverSink header comment


def test_all_donor_mp3s_present():
    paths = mp3_paths()
    assert len(paths) == 17
    assert all(p.suffix == ".mp3" and p.is_file() for p in paths)
