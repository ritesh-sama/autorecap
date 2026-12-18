import unittest
from unittest.mock import Mock
from stages.identity import apply_correction, cast_names, check_rewrite, corrections
from stages.script import _approved, _commentary


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.context = dict(speech=[], events=[], cast=["Loki", "Hulk"])
        self.row = dict(kind="story", verified=True, identity="confirmed",
                        names=["Hulk", "Loki"], score=5,
                        line="Hulk grabs Loki by the ankle.",
                        cues={"Hulk": "massive build and green skin",
                              "Loki": "horned helmet and distinctive armor"},
                        neutral="A large green creature walks away from a group of people.")

    def test_silent_interaction(self):
        self.assertEqual(_approved(self.row, self.context), self.row["line"])
        self.assertEqual(cast_names({"characters":[{"name":"Bruce Banner","aliases":["Hulk"]}]}),
                         ["Bruce Banner","Hulk"])

    def test_unverified_name(self):
        self.assertFalse(_approved(self.row, dict(self.context,cast=[])))
        self.assertFalse(_approved(dict(self.row,cues={}), self.context))
        self.assertFalse(_approved(dict(self.row,kind="intro"), self.context))
        self.assertFalse(_approved(dict(self.row,line="Hulk and Loki race after Thor."), self.context))

    def test_saved_line(self):
        original = dict(self.row,identity="visible",line=self.row["neutral"])
        self.assertFalse(corrections("other-video",28.27))
        self.assertIs(apply_correction(original,self.context),original)
        context = dict(self.context, confirmed={"Hulk":"large green muscular humanoid leaving the group"})
        self.assertEqual(_approved(apply_correction(original,context),context),
                         "Hulk walks away from a group of people.")

    def test_actor_order(self):
        for line in ["Loki grabs Hulk by the ankle.", "He grabs Loki by the ankle.",
                     "A big green creature grabs Loki."]:
            with self.assertRaises(ValueError):
                check_rewrite(line,self.row["names"],[])
        check_rewrite("He charges through the doors.",["Hulk"],["Hulk"])

    def test_failed_rewrite_preserves_name(self):
        ctx = Mock()
        ctx.get.side_effect = {"outline": {}, "transcript":[]}.get
        ctx.llm.return_value.generate.return_value = (
            '{"groups":[[{"id":0,"text":"A large green creature runs away."}]]}')
        sections = [dict(text=self.row["line"],center=28,names=self.row["names"])]
        _commentary(ctx,sections)
        self.assertEqual(sections[0]["text"],self.row["line"])


if __name__ == "__main__":
    unittest.main()
