"""Run with python -m unittest discover modules/local/fastq_attach_umi/tests."""

import gzip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[4] / "bin/attach_umi.py"


def record(name, bases, quality):
    return f"@{name}\n{bases}\n+\n{quality}\n"


class AttachUmiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def attach(self, r1, r2, umi, *options, error=None):
        files = ["r1.fq.gz", "r2.fq.gz", "index.fastq"]
        for name, content in zip(files, [r1, r2, umi]):
            opener = gzip.open if name.endswith(".gz") else open
            with opener(self.root / name, "wt") as out:
                out.write(content)
        result = subprocess.run(
            [
                sys.executable, SCRIPT, "--prefix", "S",
                "--read1", files[0], "--read2", files[1], "--umi", files[2], *options,
            ],
            cwd=self.root,
            text=True,
            capture_output=True,
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)

    def output(self, mate):
        with gzip.open(self.root / f"S.umi_{mate}.fastq.gz", "rt") as src:
            return src.read()

    def test_rejects_ambiguous_separator(self):
        read = record("cluster", "ACGTA", "IIIII")
        self.attach(read, read, read, "--separator", "A", error="invalid choice")

    def test_full_index_sequence_and_original_mate_comments(self):
        clusters = ["TEST:1:FC:1:1101:1026:1077", "TEST:1:FC:1:1101:1082:1077"]
        umis = ["ATATTCTATAGG", "GCTTATGGCTCT"]
        # The index can share the read number of the biological second mate.
        comment = ":N:0:GAACGAAG+GGTGATTC"
        r1 = "".join(record(f"{name} 1{comment}", "ACTG", "I#IJ") for name in clusters)
        r2 = "".join(record(f"{name} 2{comment}", "TGCA", "HII!") for name in clusters)
        index = "".join(
            record(f"{name} 2{comment}", umi, qual)
            for name, umi, qual in zip(clusters, umis, ["9JJJJJJJ9JJJ", "JJJJJJJJJJJJ"])
        )
        self.attach(r1, r2, index)
        for mate, original in enumerate([r1, r2], 1):
            expected = original
            for name, umi in zip(clusters, umis):
                expected = expected.replace(name, f"{name}:{umi}")
            self.assertEqual(self.output(mate), expected)
        self.assertEqual((self.root / "index.fastq").read_text(), index)
        self.assertIn("S\t2\t12\t0.00\t39.58\t91.67", (self.root / "S.umi_mqc.tsv").read_text())

    def test_legacy_names_low_quality_and_ambiguous_bases(self):
        self.attach(
            record("a/1", "AT", "II"), record("a/2", "TA", "JJ"), record("a/3", "ANT", "!!!"),
            "--separator", "_",
        )
        self.assertEqual(self.output(1), record("a_ANT", "AT", "II"))
        self.assertEqual(self.output(2), record("a_ANT", "TA", "JJ"))
        self.assertIn("S\t1\t3\t100.00\t0.00\t0.00", (self.root / "S.umi_mqc.tsv").read_text())

    def test_mismatches_and_extra_records_in_any_file(self):
        a, b = record("a", "AT", "II"), record("b", "AT", "II")
        for i in range(3):
            for problem, replacement in [
                ("Mismatched read IDs", b),
                ("Unequal read counts", a + b),
                ("Unequal read counts", ""),
                ("malformed FASTQ", a[:-2]),
                ("malformed FASTQ", "broken\nAT\n+\nII\n" + a),
                ("malformed FASTQ", "  \nAT\n+\nII\n"),
            ]:
                with self.subTest(file=i, replacement=replacement):
                    files = [a, a, a]
                    files[i] = replacement
                    self.attach(*files, error=problem)

    def test_invalid_umi(self):
        a, b = record("a", "AT", "II"), record("b", "AT", "II")
        self.attach("", "", "", error="Empty input")
        self.attach(a, a, record("a", "A+", "II"), error="invalid UMI")
        self.attach(a + b, a + b, a + record("b", "ACT", "III"), error="expected 2 UMI bases")
