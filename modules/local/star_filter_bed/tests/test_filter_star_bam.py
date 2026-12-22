"""Run with python -m unittest discover modules/local/star_filter_bed/tests (requires pysam)."""

import gzip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pysam


SCRIPT = Path(__file__).resolve().parents[4] / "bin/filter_star_bam.py"


def record(name, ref="host", start=0, cigar="10M", flag=0, mate="*", nh=1):
    pos = start + 1 if ref != "*" else 0
    mate_pos = 1 if mate != "*" else 0
    return f"{name}\t{flag}\t{ref}\t{pos}\t255\t{cigar}\t{mate}\t{mate_pos}\t0\t*\t*\tNH:i:{nh}"


def write_bam(path, refs, records):
    header = {"SQ": [{"SN": ref, "LN": 100} for ref in refs]}
    with pysam.AlignmentFile(path, "wb", header=header) as bam:
        for line in records:
            bam.write(pysam.AlignedSegment.fromstring(line, bam.header))


class TestStarFilter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fai = self.root / "genome.fa.fai"
        self.fai.write_text("host\t100\nfirst\t100\nextra\t100\n")
        self.bed = "extra\t50\t100\nextra\t0\t50\nhost\t20\t30\n"

    def run_filter(self, records, *args, check=True):
        names = list(dict.fromkeys(line.split("\t")[0] for line in records))
        write_bam(self.root / "g.bam", ["first", "extra", "host"], records)
        write_bam(self.root / "t.bam", ["tx"], [record(name, "tx") for name in names])
        (self.root / "Log.final.out").write_text(f" Number of input reads |\t{len(names)}\n")
        with gzip.open(self.root / "exclude.bed.gz", "wt") as out:
            out.write(self.bed)
        return subprocess.run(
            [sys.executable, SCRIPT, "--sample", "S", "--genome", "g.bam", "--transcriptome", "t.bam",
             "--log", "Log.final.out", "--bed", "exclude.bed.gz", "--fai", self.fai, *args],
            cwd=self.root, check=check, text=True, stderr=subprocess.PIPE,
        )

    def test_whole_fragment_exclusion_prunes_only_the_retained_header(self):
        with gzip.open(self.root / "reads.fq.gz", "wt") as out:
            for name in ["pair", "multi", "partial", "keep"]:
                out.write(f"@{name}/1\nAC\n+\nII\n")
        self.run_filter([
            record("pair", flag=99, mate="="),
            record("multi", nh=2),
            record("partial", "extra", flag=73),
            record("keep", flag=99, mate="="),
            record("multi", "extra", flag=256, nh=2),
            record("pair", start=29, flag=147, mate="="),
            record("partial", "*", cigar="*", flag=133, mate="extra", nh=0),
            record("keep", start=65, flag=147, mate="="),
        ], "--reads", "reads.fq.gz", "--unmapped", "reads.fq.gz")
        with pysam.AlignmentFile(self.root / "g.bam") as bam:
            references = bam.header.to_dict()["SQ"]
        with pysam.AlignmentFile(self.root / "S.Aligned.out.bam") as bam:
            self.assertEqual(bam.header.to_dict()["SQ"], [references[0], references[2]])
            self.assertEqual(
                [(r.query_name, r.reference_name, r.next_reference_name) for r in bam],
                [("keep", "host", "host"), ("keep", "host", "host")],
            )
        with pysam.AlignmentFile(self.root / "S.excluded.bam") as bam:
            self.assertTrue(bam.has_index())
            self.assertEqual(bam.header.to_dict()["SQ"], references)
            self.assertCountEqual([r.query_name for r in bam], ["pair", "multi", "partial"] * 2)
        with pysam.AlignmentFile(self.root / "S.Aligned.toTranscriptome.out.bam") as bam:
            self.assertEqual([(r.query_name, r.reference_name) for r in bam], [("keep", "tx")])
        for output in ["clean", "unmapped"]:
            with gzip.open(self.root / f"S.{output}_1.fastq.gz", "rt") as reads:
                self.assertEqual(reads.read(), "@keep/1\nAC\n+\nII\n")
        self.assertIn("S\t4\t3\t1\t1\t100.0", (self.root / "S.exclusion_mqc.tsv").read_text())

    def test_only_aligned_bases_trigger_exclusion(self):
        self.run_filter([
            record("left", start=10), record("right", start=30),
            record("intron", start=10, cigar="10M10N10M"),
            record("deletion", start=10, cigar="10M10D10M"),
            record("match", start=19, cigar="2="), record("mismatch", start=29, cigar="1X"),
            record("supplementary"), record("supplementary", start=20, flag=2048),
            record("unmapped", "*", cigar="*", flag=4, nh=0),
        ], "--csi", "--keep-unmapped")
        self.assertTrue((self.root / "S.excluded.bam.csi").exists())
        with pysam.AlignmentFile(self.root / "S.Aligned.out.bam") as bam:
            self.assertEqual([r.query_name for r in bam], ["left", "right", "intron", "deletion", "unmapped"])
        self.assertEqual((self.root / "percent_mapped.txt").read_text().strip(), "80.0")

    def test_all_or_no_fragments_excluded(self):
        cases = [
            ("first\t0\t100\nextra\t0\t100\nhost\t0\t100\n", 1),
            ("extra\t0\t99\n", 0),
        ]
        for self.bed, count in cases:
            with self.subTest(bed=self.bed):
                self.run_filter([record("read", "extra", start=99, cigar="1M")])
                with pysam.AlignmentFile(self.root / "S.excluded.bam") as bam:
                    self.assertEqual(bam.count("extra"), count)
                with pysam.AlignmentFile(self.root / "S.Aligned.out.bam", check_sq=False) as bam:
                    self.assertEqual(bam.references, () if count else ("first", "extra", "host"))
                    self.assertEqual([r.query_name for r in bam], [] if count else ["read"])
                self.assertEqual(float((self.root / "percent_mapped.txt").read_text()), 100 * (1 - count))

    def test_clears_coordinates_on_pruned_references_for_retained_unmapped_records(self):
        self.run_filter([
            record("unmapped", "extra", start=42, cigar="*", flag=77, mate="extra", nh=0)
        ], "--keep-unmapped")
        with pysam.AlignmentFile(self.root / "S.Aligned.out.bam") as bam:
            read = next(bam)
            self.assertTrue(read.is_unmapped)
            self.assertEqual((read.reference_id, read.reference_start), (-1, -1))
            self.assertEqual((read.next_reference_id, read.next_reference_start), (-1, -1))

    def test_capped_multimappers_and_tied_primary_alignments(self):
        self.run_filter([
            record("unique"),
            record("host_only", nh=200),
            record("rrna_only", "extra", nh=200),
            record("mixed", nh=2), record("mixed", "extra", nh=2),
        ])
        with pysam.AlignmentFile(self.root / "S.Aligned.out.bam") as bam:
            self.assertEqual([(r.query_name, r.get_tag("NH")) for r in bam], [("unique", 1), ("host_only", 200)])
        with pysam.AlignmentFile(self.root / "S.excluded.bam") as bam:
            self.assertCountEqual([r.query_name for r in bam], ["rrna_only", "mixed", "mixed"])
        self.assertIn("S\t4\t2\t2\t1\t50.0", (self.root / "S.exclusion_mqc.tsv").read_text())

    def test_reject_invalid_intervals(self):
        for self.bed in ("", "unknown 1 10", "extra -1 100", "extra 0 101", "extra 0 0"):
            with self.subTest(bed=self.bed):
                self.assertNotEqual(self.run_filter([record("read")], check=False).returncode, 0)

    def test_reject_reference_mismatches(self):
        cases = [
            ("", "extra (STAR 100, FASTA missing)"),
            ("extra\t100\nother\t100\n", "other (STAR missing, FASTA 100)"),
            ("extra\t99\n", "extra (STAR 100, FASTA 99)"),
        ]
        for extra_contigs, expected in cases:
            with self.subTest(expected=expected):
                self.fai.write_text("first\t100\nhost\t100\n" + extra_contigs)
                result = self.run_filter([record("read", "extra")], check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertFalse((self.root / "S.Aligned.out.bam").exists())


if __name__ == "__main__":
    unittest.main()
