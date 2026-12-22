process FASTQ_ATTACH_UMI {
    tag "${meta.id} lane ${lane}"
    label 'process_single'

    conda "${moduleDir}/environment.yml"
    container "${workflow.containerEngine in ['singularity', 'apptainer'] && !task.ext.singularity_pull_docker_container
        ? 'https://community-cr-prod.seqera.io/docker/registry/v2/blobs/sha256/6b/6bb45b3a3fed2ebd55af1322a927ea11a751b8b62e542021dbf5be0d375abbb7/data'
        : 'community.wave.seqera.io/library/python:3.12.12--2411dfb0536aecdf'}"

    input:
    tuple val(meta), val(lane), val(total), path(r1, stageAs: 'r1/*'), path(r2, stageAs: 'r2/*'), path(umi, stageAs: 'umi/*')

    output:
    tuple val(meta), val(lane), val(total), path('*.umi_1.fastq.gz'), path('*.umi_2.fastq.gz'), eval('cat umi_length.txt'), emit: reads
    tuple val(meta), path('*.umi_mqc.tsv'), emit: stats
    tuple val("${task.process}"), val('python'), eval('python --version | cut -d " " -f 2'), emit: versions_python, topic: versions

    script:
    def prefix = total > 1 ? "${meta.id}.lane${lane}" : meta.id
    """
    attach_umi.py --prefix '${prefix}' --separator '${meta.umi_separator}' \\
        --read1 '${r1}' --read2 '${r2}' --umi '${umi}'
    """

    stub:
    def prefix = total > 1 ? "${meta.id}.lane${lane}" : meta.id
    """
    touch '${prefix}.umi_1.fastq.gz' '${prefix}.umi_2.fastq.gz' '${prefix}.umi_mqc.tsv'
    echo 12 > umi_length.txt
    """
}
