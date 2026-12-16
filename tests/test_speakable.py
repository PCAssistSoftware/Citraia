"""Tests for writing text the way it is said (dates, money, abbreviations and symbols) before it goes to the voice."""

from __future__ import annotations

import pytest

from citraia.webui.speakable import speakable
from citraia.webui.voice_out import clean_for_speech


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("The meeting is on 16/12/2026 at 14:30.", "The meeting is on 16 December 2026 at 14:30."),
        ("Due 25/12/2026.", "Due 25 December 2026."),
        ("The US way is 12/25/2026.", "The US way is 25 December 2026."),
        ("It was 2026-12-16 when it shipped.", "It was 16 December 2026 when it shipped."),
        ("Not a date: 13/13/2026.", "Not a date: 13/13/2026."),
        ("Released 16 Dec. 2026.", "Released 16 December 2026."),
        ("Back on Dec 16 and again on 3 Mar.", "Back on December 16 and again on 3 March."),
        ("In Dec we always rest.", "In Dec we always rest."),
    ],
)
def test_dates_are_said_in_full(written: str, said: str):
    assert speakable(written) == said


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("It costs $1,234.56 in total.", "It costs 1,234 dollars and 56 cents in total."),
        ("Only £5 each.", "Only 5 pounds each."),
        ("Just $1.", "Just 1 dollar."),
        ("About $2.5 million a year.", "About 2.5 million dollars a year."),
        ("A $5k budget.", "A 5 thousand dollars budget."),
        ("Now €0.99.", "Now 99 cents."),
        ("Was £3.20.", "Was 3 pounds and 20 pence."),
        ("Exactly $100.00.", "Exactly 100 dollars."),
    ],
)
def test_money_is_said_with_its_unit(written: str, said: str):
    assert speakable(written) == said


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("Version 0.3.47 is out.", "Version 0 point 3 point 47 is out."),
        ("Version 0.3.47.", "Version 0 point 3 point 47."),
        ("The address is 192.168.0.1 here.", "The address is 192 point 168 point 0 point 1 here."),
        ("It is 3.5 litres.", "It is 3.5 litres."),
        ("See pages 12-15 and 1999-2004.", "See pages 12 to 15 and 1999 to 2004."),
        ("Call 555-1234.", "Call 555-1234."),
        ("Counting down 15-12.", "Counting down 15-12."),
    ],
)
def test_versions_and_ranges(written: str, said: str):
    assert speakable(written) == said


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("Use a fruit, e.g. a lemon.", "Use a fruit, for example, a lemon."),
        ("It is simple, i.e. nothing special.", "It is simple, that is, nothing special."),
        ("Apples, pears, etc. Then bread.", "Apples, pears, and so on. Then bread."),
        ("Apples, etc. and more.", "Apples, and so on and more."),
        ("Bring apples etc.", "Bring apples and so on."),
        ("Cats vs. dogs.", "Cats versus dogs."),
        ("See pp. 12-15 and ch. 3, fig. 2.", "See pages 12 to 15 and chapter 3, figure 2."),
        ("Item No. 5.", "Item number 5."),
        ("Ask Dr. Smith.", "Ask Dr. Smith."),
    ],
)
def test_abbreviations_are_spelled_out(written: str, said: str):
    assert speakable(written) == said


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("R&D and Q & A.", "R and D and Q and A."),
        ("Tom & Jerry.", "Tom and Jerry."),
        ("Write it in C# or C++ on .NET.", "Write it in C sharp or C plus plus on dot net."),
        ("The setting is read_aloud.", "The setting is read aloud."),
        ("Open 24/7.", "Open 24 7."),
        ("Wait - then go.", "Wait, then go."),
        ("Wait — then go.", "Wait, then go."),
        ("About ~5 minutes, issue #12.", "About 5 minutes, issue number 12."),
        ("It took ~5 minutes, and/or more.", "It took about 5 minutes, and or more."),
    ],
)
def test_symbols_are_said_as_words(written: str, said: str):
    assert speakable(written) == said


def test_the_apps_name_is_respelled_so_the_voice_says_it_right():
    from citraia.modules.speech import spoken_name

    assert spoken_name("Hello, I am Citraia.") == "Hello, I am Sitray-uh."
    assert spoken_name("Citraia's memory and CITRAIA") == "Sitray-uh's memory and Sitray-uh"
    assert spoken_name("Citraiana") == "Citraiana"  # only the whole word
    assert spoken_name(spoken_name("Citraia")) == "Sitray-uh"


def test_the_rewriting_is_part_of_cleaning_a_reply():
    assert (
        clean_for_speech("**Due** 16/12/2026 - see pp. 3-5.")
        == "Due 16 December 2026, see pages 3 to 5."
    )
