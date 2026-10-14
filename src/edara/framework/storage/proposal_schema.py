"""Immutable proposal versions and scientific dependencies; no execution queue."""

SQL = """
CREATE TABLE proposal_goals(run_id TEXT,target_id TEXT,lineage_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,target_id),UNIQUE(run_id,lineage_id));
CREATE TABLE proposal_artifacts(run_id TEXT,artifact_id TEXT,family_id TEXT,version INTEGER,
 task_id TEXT,subject_id TEXT,kind TEXT,content_hash TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,artifact_id),UNIQUE(run_id,family_id,version),
 FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE proposal_heads(run_id TEXT,family_id TEXT,artifact_id TEXT,
 PRIMARY KEY(run_id,family_id),FOREIGN KEY(run_id,artifact_id) REFERENCES proposal_artifacts);
CREATE TABLE proposal_dependencies(run_id TEXT,artifact_id TEXT,dependency_id TEXT,kind TEXT,
 fingerprint TEXT,PRIMARY KEY(run_id,artifact_id,dependency_id,kind),
 FOREIGN KEY(run_id,artifact_id) REFERENCES proposal_artifacts);
CREATE TABLE proposal_invalidations(run_id TEXT,artifact_id TEXT,cause_id TEXT,reason TEXT,
 PRIMARY KEY(run_id,artifact_id,cause_id),FOREIGN KEY(run_id,artifact_id) REFERENCES proposal_artifacts);
CREATE TABLE proposal_reads(run_id TEXT,task_id TEXT,artifact_id TEXT,data TEXT,
 PRIMARY KEY(run_id,task_id,artifact_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE proposal_commits(run_id TEXT,task_id TEXT,fingerprint TEXT,
 PRIMARY KEY(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE proposal_revisions(run_id TEXT,lineage_id TEXT,kind TEXT,task_id TEXT,record TEXT,
 PRIMARY KEY(run_id,lineage_id,kind),UNIQUE(run_id,task_id),
 FOREIGN KEY(run_id,lineage_id) REFERENCES proposal_goals(run_id,lineage_id));
"""
