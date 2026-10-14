"""New v6 persisted facts; graph positions remain exclusively in checkpoints."""

SQL = """
CREATE TABLE live_configs(run_id TEXT PRIMARY KEY REFERENCES runs,data TEXT NOT NULL);
CREATE TABLE operation_raw_responses(operation_id TEXT PRIMARY KEY REFERENCES operations,reference TEXT NOT NULL);
CREATE TABLE operation_metering(operation_id TEXT PRIMARY KEY REFERENCES operations,data TEXT NOT NULL);
CREATE TABLE format_repairs(run_id TEXT,task_id TEXT,operation_id TEXT NOT NULL,original_operation_id TEXT NOT NULL,data TEXT NOT NULL,
 PRIMARY KEY(run_id,task_id),UNIQUE(operation_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE report_snapshots(run_id TEXT,snapshot_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,snapshot_id),FOREIGN KEY(run_id) REFERENCES runs);
CREATE TABLE report_sessions(run_id TEXT,snapshot_id TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,snapshot_id),FOREIGN KEY(run_id,snapshot_id) REFERENCES report_snapshots);
CREATE TABLE report_reads(run_id TEXT,task_id TEXT,snapshot_id TEXT,basis_key TEXT,
 PRIMARY KEY(run_id,task_id,snapshot_id,basis_key),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE report_artifacts(run_id TEXT,report_artifact_id TEXT,task_id TEXT,snapshot_id TEXT,kind TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,report_artifact_id),UNIQUE(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE report_compilations(run_id TEXT,operation_id TEXT,input_fingerprint TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,operation_id),FOREIGN KEY(run_id) REFERENCES runs);
CREATE TABLE research_deliveries(run_id TEXT,delivery_id TEXT,input_fingerprint TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,delivery_id),FOREIGN KEY(run_id) REFERENCES runs);
CREATE TABLE external_evaluations(run_id TEXT,evaluation_id TEXT,task_id TEXT,proposal_id TEXT,judge_id TEXT,dimension TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,evaluation_id),UNIQUE(run_id,proposal_id,judge_id,dimension),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE evaluation_sessions(run_id TEXT PRIMARY KEY REFERENCES runs,manifest_id TEXT,data TEXT NOT NULL);
CREATE TABLE evaluation_tasks(run_id TEXT,task_id TEXT,packet_ref TEXT NOT NULL,
 PRIMARY KEY(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
"""
