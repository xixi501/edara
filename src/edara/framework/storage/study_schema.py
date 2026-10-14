"""Study facts extend immutable proposal versions; no second execution queue."""

SQL = """
CREATE TABLE operation_resources(operation_id TEXT PRIMARY KEY REFERENCES operations,resource_key TEXT NOT NULL);
CREATE TABLE study_goals(run_id TEXT,target_id TEXT,lineage_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,target_id),FOREIGN KEY(run_id,lineage_id) REFERENCES proposal_goals(run_id,lineage_id));
CREATE TABLE study_resources(run_id TEXT,resource_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,resource_id),FOREIGN KEY(run_id) REFERENCES runs);
CREATE TABLE study_commitments(run_id TEXT,commitment_id TEXT,task_id TEXT,fingerprint TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,commitment_id),UNIQUE(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE study_jobs(run_id TEXT,commitment_id TEXT,task_id TEXT,operation_id TEXT,request TEXT,observation TEXT,
 PRIMARY KEY(run_id,commitment_id),UNIQUE(run_id,task_id),
 FOREIGN KEY(run_id,commitment_id) REFERENCES study_commitments(run_id,commitment_id));
CREATE TABLE study_collections(run_id TEXT,commitment_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,commitment_id),FOREIGN KEY(run_id,commitment_id) REFERENCES study_commitments(run_id,commitment_id));
CREATE TABLE study_repairs(run_id TEXT,lineage_id TEXT,number INTEGER,task_id TEXT,record TEXT,
 PRIMARY KEY(run_id,lineage_id,number),UNIQUE(run_id,task_id),CHECK(number BETWEEN 1 AND 2),
 FOREIGN KEY(run_id,lineage_id) REFERENCES proposal_goals(run_id,lineage_id));
CREATE TABLE study_exposures(run_id TEXT,task_id TEXT,result_id TEXT,
 PRIMARY KEY(run_id,task_id,result_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
"""
