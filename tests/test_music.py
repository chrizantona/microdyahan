import unittest

from music import Queue, Track

a, b, c = [Track("Audius", x, x, "artist", 60) for x in "abc"]


class QueueTests(unittest.TestCase):
    def test_repeat_and_skip(self):
        q = Queue()
        q.add([a, b, c])
        self.assertEqual(q.advance(), a)
        q.repeat = "one"
        self.assertEqual(q.advance(), a)
        self.assertEqual(q.advance("skip"), b)
        q.repeat = "all"
        self.assertEqual(q.advance(), c)
        self.assertEqual(q.advance(), b)
        self.assertEqual(q.advance("error"), c)
        self.assertIsNone(q.advance("error"))

    def test_edit_queue_while_playing(self):
        from music import Problem

        q = Queue()
        q.add([a, b, c])
        q.advance()
        q.move(2, 1)
        self.assertEqual(q.pending, [c, b])
        with self.assertRaises(Problem):
            q.remove(0)
        q.shuffle()
        self.assertCountEqual(q.pending, [b, c])
        self.assertEqual(q.current, a)
        first, second = q.pending
        self.assertEqual(q.remove(1), first)
        self.assertEqual(q.pending, [second])
        with self.assertRaises(Problem):
            q.add([a] * 501)
        self.assertEqual(len(q.pending), 1)


class LibraryTests(unittest.TestCase):
    def test_personal_playlists(self):
        import tempfile

        from music import LIKES, Library, Problem

        with tempfile.TemporaryDirectory() as folder:
            path = folder + "/library.db"
            lib = Library(path)
            lib.create(11, "Дорога")
            self.assertEqual(lib.save(11, "Дорога", [b, a, b]), 2)
            self.assertTrue(lib.like(11, a))
            lib.close()
            lib = Library(path)
            self.addCleanup(lib.close)
            self.assertEqual(lib.tracks(11, "Дорога"), [b, a])
            self.assertEqual(lib.tracks(11, LIKES), [a])
            self.assertEqual(lib.names(12), [])
            with self.assertRaises(Problem):
                lib.tracks(12, "Дорога")
            self.assertFalse(lib.like(11, a))
            self.assertEqual(lib.tracks(11, LIKES), [])
            lib.remove(11, "Дорога", 1)
            self.assertEqual(lib.tracks(11, "Дорога"), [a])
            lib.delete(11, "Дорога")
            self.assertEqual(lib.names(11), [])

    def test_pair_once(self):
        from music import Library, Problem

        lib = Library(":memory:")
        self.addCleanup(lib.close)
        code = lib.issue(123, 321)
        lib.pair(444, code)
        self.assertEqual(lib.linked(444), (123, 321))
        with self.assertRaises(Problem):
            lib.pair(555, code)
        lib.unlink(123)
        self.assertIsNone(lib.linked(444))
