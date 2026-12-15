-- REVIEW PROPOSAL ONLY. No official migration number, no automatic deployment.
-- SUPERSEDED KEY CANDIDATE. Final event/user/assignment uniqueness awaits owner review.
-- Kept only for the isolated prototype harness. Do not deploy this SQL.
-- No event source/table/baseline is created. An owner-reviewed event reader is required.
CREATE TABLE deadline_confirmations_draft (
  event_id VARCHAR(80) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  user_id INTEGER NOT NULL,
  task_id BIGINT NOT NULL,
  assignment_revision INTEGER NOT NULL,
  due_date DATE NOT NULL,
  confirmed_at DATETIME(6) NOT NULL,
  PRIMARY KEY (event_id, user_id),
  INDEX ix_deadline_confirmation_account (user_id, confirmed_at),
  CONSTRAINT fk_deadline_confirmation_user FOREIGN KEY (user_id)
    REFERENCES users(id) ON DELETE RESTRICT,
  CONSTRAINT fk_deadline_confirmation_assignment FOREIGN KEY (task_id, assignment_revision)
    REFERENCES task_assignments(task_id, revision) ON DELETE RESTRICT
) ENGINE=InnoDB;
