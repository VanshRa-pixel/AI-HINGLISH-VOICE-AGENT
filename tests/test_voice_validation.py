from app.utils.validation import normalize_indian_mobile, spoken_digits, is_indian_pin

def test_indian_mobile_exact_ten_digits():
    assert normalize_indian_mobile("9876543210")[0] == "9876543210"
    assert normalize_indian_mobile("+91 98765-43210")[0] == "9876543210"

def test_indian_mobile_incomplete_and_overlong_are_rejected():
    assert "remaining 4 digits" in normalize_indian_mobile("343344")[1]
    assert "remaining 1 digit" in normalize_indian_mobile("987654321")[1]
    assert "more than 10" in normalize_indian_mobile("98765432101")[1]

def test_indian_mobile_rejects_invalid_leading_digit():
    assert "valid Indian mobile" in normalize_indian_mobile("1234567890")[1]

def test_digit_readback_is_individual():
    assert spoken_digits("9876543210") == "9, 8, 7, 6, 5, 4, 3, 2, 1, 0"

def test_indian_pin_is_exact_six_digits():
    assert is_indian_pin("110059")
    assert not is_indian_pin("11005")
    assert not is_indian_pin("0110059")


def test_spoken_digit_words_are_recognized_for_phone_and_pin():
    from app.utils.validation import extract_digit_sequence
    spoken = "nine eight seven six five four three two one zero"
    assert extract_digit_sequence(spoken) == "9876543210"
    assert normalize_indian_mobile(spoken)[0] == "9876543210"
    assert is_indian_pin("one one zero zero five nine")


def test_double_and_triple_digit_grouping_is_supported():
    from app.utils.validation import extract_digit_sequence
    assert extract_digit_sequence("double nine eight seven") == "9987"
    assert extract_digit_sequence("triple one two") == "1112"
