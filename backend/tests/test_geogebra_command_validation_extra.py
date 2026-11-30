from research_diagrams import validate_geogebra


def validate(commands):
    return validate_geogebra({"type": "geogebra2d", "commands": commands})


def test_unknown_bracket_commands_are_rejected_even_when_nested():
    assert validate(["q=SetColor[A,1,0,0]"]) is None
    assert validate(["SetColor[A,1,0,0]"]) is None
    assert validate(["q=Point(SetColor[A,1,0,0])"]) is None


def test_scalar_definitions_do_not_authorize_command_names():
    assert validate(["UnknownCmd=1", "p=Point(UnknownCmd(1))"]) is None


def test_known_bracket_commands_and_custom_functions_remain_available():
    result = validate(["A=(0,0)", "B=(1,1)", "s=segment[A,B]"])
    assert result is not None
    assert result["commands"][-1] == "s=Segment[A,B]"
    assert validate(["f(x)=x^2", "A=(1,f(2))"]) is not None
