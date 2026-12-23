"""Which functions a JS object body declares (`function_names` when the caller gives none)."""

import unittest

from appsmith_mcp.utils import parse_function_names


class ParseFunctionNamesTests(unittest.TestCase):
    def check(self, inner, expected):
        with self.subTest(inner=inner):
            self.assertEqual(parse_function_names("export default {\n" + inner + "\n}"), expected)

    def test_every_way_to_write_a_function(self):
        self.check("a () { return 1 },\n async b () {},\n c: () => 1,\n d: async (x) => x,\n e: function () {},\n"
                   " f: async function () {},\n g: x => x,\n async h() {}, *i() {}, 'j': () => 1, async () {}",
                   ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "async"])

    def test_values_that_are_not_functions(self):
        self.check("a: 1, b: [1, () => 2], c: { d: () => 1 }, e: (1 + 2) * 3, f: 'x => 1', asyncTotal: asyncTotal + 1,"
                   " g: cond ? () => 1 : 2, h: () => 1", ["h"])

    def test_text_is_not_code(self):
        self.check("// x () {}\n a: \"} , b () {\",\n /* , c () { */ d () { return '}' + \"{\" }", ["d"])
        self.check("a () { return `}{ ${ [1].map(x => `}${x}`) } , b () {` },\n c () {}", ["a", "c"])
        self.check("a () { return s.replace(/[\"'`}/]/g, '') / 2 / 3 },\n b () { return /}{/.test(x) }", ["a", "b"])

    def test_no_object(self):
        self.assertEqual(parse_function_names("const a = 1"), [])
        self.assertEqual(parse_function_names("export default { a () {"), [])


if __name__ == "__main__":
    unittest.main()
