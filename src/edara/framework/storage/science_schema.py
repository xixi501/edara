"""Run-scoped literature facts; no graph positions or persistent execution queue."""

SQL = """
CREATE TABLE questions(run_id TEXT NOT NULL,target_id TEXT NOT NULL,data TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1,evidence_revision INTEGER NOT NULL DEFAULT 0,
 no_progress INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(run_id,target_id));
CREATE TABLE packages(run_id TEXT NOT NULL,package_id TEXT NOT NULL,task_id TEXT NOT NULL,data TEXT NOT NULL,
 PRIMARY KEY(run_id,package_id),UNIQUE(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE sources(run_id TEXT NOT NULL,source_id TEXT NOT NULL,work_key TEXT NOT NULL,data TEXT NOT NULL,
 PRIMARY KEY(run_id,source_id),UNIQUE(run_id,work_key));
CREATE TABLE source_revisions(run_id TEXT,source_id TEXT,revision INTEGER,data TEXT NOT NULL,
 PRIMARY KEY(run_id,source_id,revision),FOREIGN KEY(run_id,source_id) REFERENCES sources);
CREATE TABLE source_aliases(run_id TEXT,alias TEXT,source_id TEXT,PRIMARY KEY(run_id,alias),
 FOREIGN KEY(run_id,source_id) REFERENCES sources);
CREATE TABLE source_targets(run_id TEXT,source_id TEXT,target_id TEXT,PRIMARY KEY(run_id,source_id,target_id),
 FOREIGN KEY(run_id,source_id) REFERENCES sources);
CREATE TABLE task_sources(run_id TEXT,task_id TEXT,source_id TEXT,PRIMARY KEY(run_id,task_id,source_id),
 FOREIGN KEY(run_id,task_id) REFERENCES tasks,FOREIGN KEY(run_id,source_id) REFERENCES sources);
CREATE TABLE searches(run_id TEXT,search_id TEXT,task_id TEXT,operation_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,search_id),UNIQUE(run_id,operation_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE documents(run_id TEXT,document_id TEXT,source_id TEXT,cache_key TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,document_id),UNIQUE(run_id,source_id,cache_key),FOREIGN KEY(run_id,source_id) REFERENCES sources);
CREATE TABLE document_heads(run_id TEXT,source_id TEXT,document_id TEXT,PRIMARY KEY(run_id,source_id),
 FOREIGN KEY(run_id,document_id) REFERENCES documents);
CREATE TABLE document_receipts(run_id TEXT,operation_id TEXT,parser_key TEXT,document_id TEXT,fingerprint TEXT,
 PRIMARY KEY(run_id,operation_id,parser_key),FOREIGN KEY(run_id,document_id) REFERENCES documents);
CREATE TABLE science_reads(run_id TEXT,task_id TEXT,span_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,task_id,span_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE science_artifacts(run_id TEXT,artifact_id TEXT,task_id TEXT,kind TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,artifact_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE artifact_targets(run_id TEXT,artifact_id TEXT,target_id TEXT,PRIMARY KEY(run_id,artifact_id,target_id),
 FOREIGN KEY(run_id,artifact_id) REFERENCES science_artifacts);
CREATE TABLE artifact_tasks(run_id TEXT,artifact_id TEXT,task_id TEXT,PRIMARY KEY(run_id,artifact_id,task_id),
 FOREIGN KEY(run_id,artifact_id) REFERENCES science_artifacts,FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE science_reviews(run_id TEXT,review_id TEXT,artifact_id TEXT,task_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,review_id),UNIQUE(run_id,task_id,artifact_id),FOREIGN KEY(run_id,artifact_id) REFERENCES science_artifacts);
CREATE TABLE science_gaps(run_id TEXT,gap_id TEXT,target_id TEXT,data TEXT NOT NULL,PRIMARY KEY(run_id,gap_id));
CREATE TABLE science_commits(run_id TEXT,task_id TEXT,fingerprint TEXT NOT NULL,progress TEXT NOT NULL,
 PRIMARY KEY(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE extraction_documents(run_id TEXT,document_id TEXT,task_id TEXT,target_id TEXT,
 PRIMARY KEY(run_id,document_id,target_id),FOREIGN KEY(run_id,document_id) REFERENCES documents);
"""
