import unittest

from code_exec.plan.parser import parse_operations
from code_exec.plan.symbols import find_symbols, replace_symbol
from code_exec.core.types import OpError

# file name -> (source, symbol, new declaration)
CASES = {
    "a.py": (
        "class Store:\n    @property\n    def total(self):\n        return 1\n\n    def other(self):\n        return 2\n",
        "Store.total", "def total(self):\n    return 10\n"),
    "a.js": (
        "class Store {\n  total(items) {\n    const s = '}';  // }\n    return `${items.map((i) => { return i })}`;\n  }\n\n  other() {\n    return /[{]/;\n  }\n}\n",
        "Store.total", "total(items) {\n  return 10;\n}"),
    "arrow.ts": (
        "export const total = async (items: Item[]): Promise<{ sum: number }> => {\n  return { sum: 1 };\n};\n\nexport const other = () => {\n  total([]);\n};\n",
        "total", "export const total = async (items: Item[]) => {\n  return { sum: 10 };\n};"),
    "view.jsx": (
        "export default function Total({ items }) {\n  return <p>Don't stop {items.length}</p>;\n}\n\nfunction other() {\n  return 2;\n}\n",
        "Total", "export default function Total({ items }) {\n  return <p>10</p>;\n}"),
    "A.java": (
        "public class Store {\n    @Override\n    public int total(List<Item> items) throws Exception {\n        if (items == null) {\n            return '}';\n        }\n        return 1;\n    }\n\n    int other() { return total(null); }\n}\n",
        "Store.total", "public int total(List<Item> items) {\n    return 10;\n}"),
    "a.c": (
        "int total(int a);\n\nstatic int\ntotal(int a)\n{\n    return a; /* } */\n}\n\nint other(void)\n{\n    if (total(1)) {\n        return 2;\n    }\n    return 0;\n}\n",
        "total", "static int\ntotal(int a)\n{\n    return 10;\n}"),
    "a.cpp": (
        "int Store::total(int a) const {\n    return a;\n}\n\nint other() {\n    return 1'000;\n}\n",
        "Store::total", "int Store::total(int a) const {\n    return 10;\n}"),
    "A.cs": (
        "namespace Shop {\n  class Store {\n    public int Total(int a)\n    {\n      var p = @\"c:\\\";\n      return a;\n    }\n  }\n}\n",
        "Store.Total", "public int Total(int a)\n{\n    return 10;\n}"),
    "a.go": (
        "func (s *Store) Total(items []Item) (interface{}, error) {\n\treturn `}`, nil\n}\n\nfunc (c *Cart) Total() int {\n\treturn 2\n}\n",
        "Store.Total", "func (s *Store) Total(items []Item) (interface{}, error) {\n\treturn 10, nil\n}"),
    "a.rs": (
        "impl<'a> Store<'a> {\n    #[inline]\n    pub fn total(&'a self) -> u32 {\n        let _ = r#\"}\"#;\n        1\n    }\n}\n\nimpl Cart {\n    pub fn total(&self) -> u32 { 2 }\n}\n",
        "Store.total", "pub fn total(&'a self) -> u32 {\n    10\n}"),
    "a.swift": (
        "struct Store {\n  func total() -> Int {\n    return 1\n  }\n}\n",
        "Store.total", "func total() -> Int {\n  return 10\n}"),
    "a.kt": (
        "class Store {\n    fun other(): Int = 1\n\n    fun total(): Int {\n        return 1\n    }\n}\n",
        "Store.total", "fun total(): Int {\n    return 10\n}"),
    "a.php": (
        "<?php\nclass Store {\n    public function total($a) {\n        return \"}\"; # }\n    }\n}\n",
        "Store.total", "public function total($a) {\n    return 10;\n}"),
    "a.rb": (
        "class Store\n  def total(items)\n    if items\n      1\n    end\n  end\n\n  def other\n    2\n  end\nend\n",
        "Store#total", "def total(items)\n  10\nend"),
}


class ReplaceSymbolTests(unittest.TestCase):
    def test_each_language(self):
        for path, (source, symbol, code) in CASES.items():
            with self.subTest(path=path):
                new, start, end = replace_symbol(path, source, symbol, code)
                lines = source.split("\n")
                result = new.split("\n")
                self.assertIn("10", new)
                # Everything outside the replaced lines is untouched.
                self.assertEqual(result[: start - 1], lines[: start - 1])
                self.assertEqual(result[len(result) - (len(lines) - end) :], lines[end:])

    def test_missing_decorator_is_kept(self):
        source, symbol, code = CASES["a.py"]
        self.assertIn("    @property\n    def total", replace_symbol("a.py", source, symbol, code)[0])

    def assertRefused(self, code_name, path, source, symbol, new="def total():\n    pass"):
        with self.assertRaisesRegex(OpError, code_name):
            replace_symbol(path, source, symbol, new)

    def test_refusals(self):
        two = "class A:\n    def total(self):\n        pass\n\nclass B:\n    def total(self):\n        pass\n"
        self.assertRefused("SYMBOL_AMBIGUOUS", "a.py", two, "total")
        self.assertRefused("SYMBOL_NOT_FOUND", "a.py", two, "missing")
        self.assertRefused("SYMBOL_UNREADABLE", "a.py", "def total(:\n", "total")
        self.assertRefused("SYMBOL_UNREADABLE", "a.js", "function total() {\n", "total")
        self.assertRefused("SYMBOL_UNSUPPORTED", "a.css", ".total {}", "total")
        self.assertRefused("SYMBOL_MISMATCH", "a.py", two, "A.total", "def renamed(self):\n    pass")
        self.assertRefused("SYMBOL_MISMATCH", "a.py", two, "A.total", "class A:\n    def total(self):\n        pass")
        self.assertRefused("SYMBOL_MISMATCH", "a.js", "function total() {\n}\n", "total", "function total() {")

    def test_declarations_without_a_clear_body_are_not_matched(self):
        for path, source in (
            ("a.ts", "const total = useCallback(() => {\n  return 1;\n}, []);\n"),
            ("a.ts", "const total = (a) => a + 1;\nfunction other() {\n}\n"),
            ("a.kt", "fun total(): Int = 1\nfun other() {\n}\n"),
            ("a.swift", "func other() {\n  total(lock) {\n    work()\n  }\n}\n"),
            ("a.kt", "interface A {\n  fun total(): Int\n  fun other() {\n  }\n}\n"),
            ("a.java", "abstract class A {\n  abstract int total();\n  void other() { total(); }\n}\n"),
        ):
            with self.subTest(source=source):
                self.assertEqual(find_symbols(path, source, "total"), [])

    def test_functions_inside_html_scripts(self):
        page = (
            "<!-- <script>function total() {}</script> -->\n<h1>Don't {stop</h1>\n"
            '<script type="application/json">{"total": 1}</script>\n'
            "<script>\n  function total(a) {\n    return `</p>${a}`;\n  }\n</script>\n<p>}</p>\n"
        )
        changed, start, end = replace_symbol("a.html", page, "total", "function total(a) {\n  return 10;\n}")
        self.assertEqual((start, end), (5, 7))
        self.assertEqual(changed, page.replace("return `</p>${a}`;", "return 10;"))

    def test_html_function_on_a_tag_line_is_not_replaced(self):
        for page in ("<script>function total() {}\n</script>\n", "<script>\nfunction total() {}</script>\n"):
            with self.subTest(page=page):
                self.assertEqual(find_symbols("a.html", page, "total"), [])

    def test_plan_syntax(self):
        for head in ("REPLACE_SYMBOL a.py:Store.total <<<", "REPLACE_SYMBOL a.py Store.total\n<<<"):
            with self.subTest(head=head):
                op = parse_operations(f"{head}\ndef total(self):\n    pass\n>>>")[0]
                self.assertEqual(op.args[1], "Store.total")
                self.assertEqual(op.command, "REPLACE_SYMBOL")


if __name__ == "__main__":
    unittest.main()
