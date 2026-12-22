#!/usr/bin/env python3
"""Attach a lane's full UMI read to both mate names and report Phred+33 metrics."""

import argparse
import gzip
import re
from itertools import zip_longest
from pathlib import Path

PRINTABLE = re.compile(rb"[!-~]+")
UMI_BASES = re.compile(rb"[ACGTN]+")
PHRED_OFFSET = 33


def records(path):
    """Read four-line FASTQ strictly so a malformed record cannot shift the triplets."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as src:
        for number, header in enumerate(src, 1):
            header = header.rstrip(b"\r\n")
            seq = src.readline().rstrip(b"\r\n")
            plus = src.readline()
            qual = src.readline().rstrip(b"\r\n")
            name = header.split(None, 1)[0] if header.startswith(b"@") else b""
            # Ignore CASAVA comments and legacy mate suffixes when comparing clusters.
            cluster = name[:-2] if name.endswith((b"/1", b"/2", b"/3")) else name
            if (
                len(cluster) <= 1
                or not PRINTABLE.fullmatch(seq)
                or not plus.startswith(b"+")
                or len(seq) != len(qual)
                or not PRINTABLE.fullmatch(qual)
            ):
                raise ValueError(f"{path}, record {number}: malformed FASTQ")
            yield cluster, header[len(name):], seq, qual


def attach(args):
    count = ambiguous = quality_sum = q30 = length = 0
    separator = args.separator.encode("ascii")
    inputs = [args.read1, args.read2, args.umi]
    with (
        gzip.GzipFile(f"{args.prefix}.umi_1.fastq.gz", "wb", compresslevel=1, mtime=0) as out1,
        gzip.GzipFile(f"{args.prefix}.umi_2.fastq.gz", "wb", compresslevel=1, mtime=0) as out2,
    ):
        triplets = zip_longest(*(records(path) for path in inputs))
        for count, triplet in enumerate(triplets, 1):
            if None in triplet:
                missing = ", ".join(str(path) for path, read in zip(inputs, triplet) if read is None)
                raise ValueError(f"Unequal read counts at record {count}, missing from {missing}")
            r1, r2, index = triplet
            if not (r1[0] == r2[0] == index[0]):
                raise ValueError(f"Mismatched read IDs at record {count}: {r1[0]!r}, {r2[0]!r}, {index[0]!r}")
            umi, quality = index[2].upper(), index[3]
            if not UMI_BASES.fullmatch(umi):
                raise ValueError(f"{args.umi}, record {count}: invalid UMI {umi!r}")
            if count == 1:
                length = len(umi)
            elif len(umi) != length:
                raise ValueError(f"{args.umi}, record {count}: expected {length} UMI bases, found {len(umi)}")

            name = r1[0] + separator + umi
            for output, (_, comment, seq, qual) in ((out1, r1), (out2, r2)):
                output.write(name + comment + b"\n" + seq + b"\n+\n" + qual + b"\n")
            ambiguous += b"N" in umi
            quality_sum += sum(quality) - PHRED_OFFSET * length
            q30 += sum(q >= PHRED_OFFSET + 30 for q in quality)

    if not count:
        raise ValueError("Empty input FASTQs")
    bases = count * length
    Path("umi_length.txt").write_text(f"{length}\n")
    Path(f"{args.prefix}.umi_mqc.tsv").write_text(
        "# id: fastq_umi\n"
        "# section_name: UMI read quality\n"
        "# plot_type: table\n"
        "Sample\tFragments\tUMI length\tUMIs with N (%)\tMean UMI quality\tUMI bases Q30 (%)\n"
        f"{args.prefix}\t{count}\t{length}\t{100 * ambiguous / count:.2f}\t"
        f"{quality_sum / bases:.2f}\t{100 * q30 / bases:.2f}\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--separator", choices=(":", "_"), default=":")
    for field in ("read1", "read2", "umi"):
        parser.add_argument(f"--{field}", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        attach(arguments)
    except (ValueError, OSError, EOFError) as exc:
        parser.exit(1, f"{arguments.prefix}: {exc}\n")
