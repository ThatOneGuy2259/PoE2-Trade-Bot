import io
import zipfile
from poe2bot.lootfilter.package import output_filename, sounds_zip_bytes, SOUNDS_ZIP_NAME


def test_output_filename_slugifies():
    assert output_filename("Uber-Strict Filter") == "Uber-Strict-Filter_GoatSounds.filter"
    assert output_filename("weird/name?? here") == "weird-name-here_GoatSounds.filter"


def test_sounds_zip_contains_all_mp3s_and_caches():
    data = sounds_zip_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        assert len(names) == 17 and all(n.endswith(".mp3") for n in names)
        assert all(z.getinfo(n).file_size > 0 for n in names)
    assert sounds_zip_bytes() is data       # cached
    assert SOUNDS_ZIP_NAME.endswith(".zip")


def test_output_filename_custom_suffix():
    assert output_filename("Uber-Strict Filter", "Price") == "Uber-Strict-Filter_Price.filter"
    assert output_filename("Uber-Strict Filter") == "Uber-Strict-Filter_GoatSounds.filter"
