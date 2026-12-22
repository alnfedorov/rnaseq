process STAR_FILTER_BED {
    tag "${meta.id}"
    label 'process_medium'

    conda "${moduleDir}/environment.yml"
    container "${workflow.containerEngine in ['singularity', 'apptainer'] && !task.ext.singularity_pull_docker_container
        ? 'https://depot.galaxyproject.org/singularity/pysam:0.22.1--py312hcfdcdd7_2'
        : 'quay.io/biocontainers/pysam:0.22.1--py312hcfdcdd7_2'}"

    input:
    tuple val(meta), path(bam, stageAs: 'genome.bam'), path(tx, stageAs: 'transcriptome.bam'), path(log_final), path(unmapped, stageAs: 'unmapped/*'), path(reads, stageAs: 'reads*/*')
    path bed
    path fai
    val keep_unmapped
    val csi

    output:
    tuple val(meta), path('*.Aligned.out.bam'), emit: bam
    tuple val(meta), path('*.Aligned.toTranscriptome.out.bam'), emit: bam_transcript
    tuple val(meta), path('*.excluded.bam'), path('*.excluded.bam.{bai,csi}'), emit: excluded
    tuple val(meta), path('*.exclusion_mqc.tsv'), emit: stats
    tuple val(meta), eval('cat percent_mapped.txt'), emit: percent_mapped
    tuple val(meta), path('*.unmapped_*.fastq.gz'), optional: true, emit: unmapped
    tuple val(meta), path('*.clean_*.fastq.gz'), optional: true, emit: reads
    tuple val("${task.process}"), val('pysam'), eval('python -c "import pysam; print(pysam.__version__)"'), emit: versions_pysam, topic: versions

    script:
    def unmapped_arg = unmapped ? "--unmapped ${unmapped}" : ''
    def reads_arg = reads ? "--reads ${reads}" : ''
    """
    filter_star_bam.py \\
        --sample '${meta.id}' --threads ${task.cpus} \\
        --genome ${bam} --transcriptome ${tx} --log ${log_final} \\
        --bed "${bed}" --fai "${fai}" \\
        ${keep_unmapped ? '--keep-unmapped' : ''} ${csi ? '--csi' : ''} \\
        ${unmapped_arg} ${reads_arg}
    """

    stub:
    def prefix = meta.id
    def mates = meta.single_end ? [1] : [1, 2]
    def files = mates.collect { n -> [
        unmapped ? "${prefix}.unmapped_${n}.fastq.gz" : '',
        reads ? "${prefix}.clean_${n}.fastq.gz" : ''
    ] }.flatten().join(' ')
    """
    touch ${prefix}.Aligned.out.bam ${prefix}.Aligned.toTranscriptome.out.bam
    touch ${prefix}.excluded.bam ${prefix}.excluded.bam.${csi ? 'csi' : 'bai'}
    touch ${prefix}.exclusion_mqc.tsv ${files}
    echo 100 > percent_mapped.txt
    """
}
