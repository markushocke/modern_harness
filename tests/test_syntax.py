from modern_harness.indexer import boundaries, chunks

def test_cpp_boundaries():
    text = "int f() { return 1; }\n\nint g() { return 2; }\n"
    rows = boundaries(text, ".cpp")
    assert rows == {0, 2}
    assert [f.line for f in chunks("a.cpp", text, syntax_rows=rows)] == [1, 3]

def test_python_boundaries():
    text = "def f():\n    return 1\n\ndef g():\n    return 2\n"
    assert boundaries(text, ".py") == {0, 3}
