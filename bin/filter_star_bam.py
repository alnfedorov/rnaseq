#!/usr/bin/env python3
"""Partition STAR alignments using BED coordinates"""

import argparse
import gzip
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

import pysam


def validate_reference(star_lengths, fai):
    with open(fai) as index:
        fasta_lengths = {
            name: int(length) for name, length, *_ in map(str.split, index)
        }

    mismatches = sorted(
        name
        for name in star_lengths.keys() | fasta_lengths.keys()
        if star_lengths.get(name) != fasta_lengths.get(name)
    )
    if mismatches:
        examples = ", ".join(
            f"{name} (STAR {star_lengths.get(name, 'missing')}, "
            f"FASTA {fasta_lengths.get(name, 'missing')})"
            for name in mismatches[:5]
        )
        raise ValueError(
            "--exclude_bed requires matching contig names and lengths in the "
            "STAR index and genome FASTA. "
            f"Found {len(mismatches)} mismatched contigs, including {examples}."
        )


def read_bed(path, lengths):
    """Merge touching or overlapping zero-based, half-open intervals per reference."""
    intervals = defaultdict(list)
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt") as bed:
        for n, line in enumerate(bed, 1):
            if not line.strip() or line.lstrip().startswith(
                ("#", "track ", "browser ")
            ):
                continue
            try:
                ref, start, end = line.split()[:3]
                start, end = int(start), int(end)
            except ValueError as exc:
                raise ValueError(
                    f"{path}:{n}: expected BED chromosome, start and end"
                ) from exc
            if ref not in lengths:
                raise ValueError(f"{path}:{n}: {ref} is absent from the STAR index")
            if not 0 <= start < end <= lengths[ref]:
                raise ValueError(
                    f"{path}:{n}: invalid interval on {ref} (length {lengths[ref]})"
                )
            intervals[ref].append((start, end))
    if not intervals:
        raise ValueError(f"{path}: no BED intervals")

    merged = {}
    for ref, ranges in intervals.items():
        blocks = []
        for start, end in sorted(ranges):
            if blocks and start <= blocks[-1][1]:
                blocks[-1] = (blocks[-1][0], max(end, blocks[-1][1]))
            else:
                blocks.append((start, end))
        merged[ref] = blocks
    return merged


def overlaps(record, intervals):
    # get_blocks() yields only M, = and X. Skipped introns and deletions do not count.
    for start, end in record.get_blocks():
        i = bisect_left(intervals, (end,))
        if i and intervals[i - 1][1] > start:
            return True
    return False


def filter_genome(args):
    # STAR's unsorted records may be interleaved. Collect hits before writing either mate.
    threads = min(args.threads, 4)
    excluded = set()
    with pysam.AlignmentFile(args.genome, "rb", threads=threads) as src:
        star_lengths = dict(zip(src.references, src.lengths))
        validate_reference(star_lengths, args.fai)
        intervals = read_bed(args.bed, star_lengths)
        targets = {src.get_tid(ref): blocks for ref, blocks in intervals.items()}
        fully_excluded = {
            src.get_tid(ref)
            for ref, blocks in intervals.items()
            if blocks == [(0, star_lengths[ref])]
        }
        header = src.header.to_dict()
        retained_sq = []
        remap = {-1: -1}
        for tid, sequence in enumerate(header["SQ"]):
            if tid in fully_excluded:
                remap[tid] = -1
            else:
                remap[tid] = len(retained_sq)
                retained_sq.append(sequence)
        if retained_sq:
            header["SQ"] = retained_sq
        else:
            del header["SQ"]
            header.setdefault("HD", {"VN": "1.6"})

        for record in src:
            tid = record.reference_id
            blocks = targets.get(tid)
            if (
                blocks
                and not record.is_unmapped
                and (tid in fully_excluded or overlaps(record, blocks))
            ):
                excluded.add(record.query_name)

    unique = 0
    tmp = Path("excluded.unsorted.bam")
    with (
        pysam.AlignmentFile(args.genome, "rb", threads=threads) as src,
        pysam.AlignmentFile(
            f"{args.sample}.Aligned.out.bam", "wb", header=header, threads=threads
        ) as clean,
        pysam.AlignmentFile(str(tmp), "wb", template=src) as removed,
    ):
        for record in src:
            if record.query_name in excluded:
                removed.write(record)
                continue
            if record.is_unmapped and not args.keep_unmapped:
                continue
            # Count a unique fragment once, including pairs where only mate 2 mapped.
            primary = not (
                record.is_unmapped or record.is_secondary or record.is_supplementary
            )
            if primary and (not record.is_read2 or record.mate_is_unmapped):
                try:
                    unique += record.get_tag("NH") == 1
                except KeyError as exc:
                    raise ValueError(
                        "STAR must emit the NH tag for --exclude_bed mapping statistics"
                    ) from exc
            if fully_excluded:
                tid, mate_tid = record.reference_id, record.next_reference_id
                record.reference_id = remap[tid]
                record.next_reference_id = remap[mate_tid]
                # An unmapped read or mate can carry a reference coordinate.
                if tid in fully_excluded:
                    record.reference_start = -1
                    record.template_length = 0
                if mate_tid in fully_excluded:
                    record.next_reference_start = -1
                    record.template_length = 0
            clean.write(record)

    output = f"{args.sample}.excluded.bam"
    pysam.sort("-@", str(args.threads), "-o", output, str(tmp))
    tmp.unlink()
    pysam.index("-c" if args.csi else "-b", output)
    return excluded, unique


def filter_transcriptome(args, excluded):
    # Preserve STAR's grouping/order for Salmon and RSEM. Transcript IDs are independent.
    output = f"{args.sample}.Aligned.toTranscriptome.out.bam"
    with (
        pysam.AlignmentFile(args.transcriptome, "rb") as src,
        pysam.AlignmentFile(
            output, "wb", template=src, threads=min(args.threads, 4)
        ) as clean,
    ):
        for record in src:
            if record.query_name not in excluded and (
                args.keep_unmapped or not record.is_unmapped
            ):
                clean.write(record)


def filter_fastqs(inputs, prefix, excluded):
    for mate, path in enumerate(inputs, 1):
        with (
            pysam.FastxFile(path) as src,
            gzip.open(f"{prefix}_{mate}.fastq.gz", "wt", compresslevel=1) as out,
        ):
            for read in src:
                # STAR strips mate suffixes from QNAME.
                name = read.name.removesuffix("/1").removesuffix("/2")
                if name not in excluded:
                    out.write(f"{read}\n")


def report(args, removed, unique):
    with open(args.log) as log:
        fields = {
            key.strip(): value
            for key, _, value in (line.partition("|") for line in log)
        }
    total = int(fields["Number of input reads"])
    retained = total - removed
    if not 0 <= unique <= retained:
        raise ValueError(
            "Inconsistent fragment counts. Check that STAR read names are unique per fragment."
        )
    pct = round(100 * unique / retained, 2) if retained else 0.0
    Path("percent_mapped.txt").write_text(f"{pct}\n")
    Path(f"{args.sample}.exclusion_mqc.tsv").write_text(
        "# id: star_bed_exclusion\n"
        "# section_name: STAR BED exclusion\n"
        "# plot_type: table\n"
        "Sample\tInput fragments\tExcluded fragments\tRetained fragments\tUnique retained\tUnique retained (%)\n"
        f"{args.sample}\t{total}\t{removed}\t{retained}\t{unique}\t{pct}\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sample", "genome", "transcriptome", "log", "bed", "fai"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--csi", action="store_true")
    parser.add_argument("--keep-unmapped", action="store_true")
    parser.add_argument("--reads", nargs="+", default=[])
    parser.add_argument("--unmapped", nargs="+", default=[])
    args = parser.parse_args()
    excluded, unique = filter_genome(args)
    filter_transcriptome(args, excluded)
    filter_fastqs(args.reads, f"{args.sample}.clean", excluded)
    filter_fastqs(args.unmapped, f"{args.sample}.unmapped", excluded)
    report(args, len(excluded), unique)


if __name__ == "__main__":
    main()
