-- =====================================================================================
--  AI Tuition app - MySQL schema  (MySQL 8.0+ / 9.x, tested target: MySQL 9.4)
--
--  The app runs this for you (Setup screen, or `python setup_db.py`): it creates the
--  `tuition` database, these tables and views, loads the study roadmap (seed_roadmap.sql)
--  and makes a MySQL user `tutor` that can only touch this one database.
--
--  To run it by hand instead (MySQL Workbench, or the mysql client as root):
--      mysql -u root -p < schema.sql
--      mysql -u root -p tuition < seed_roadmap.sql
--      CREATE USER 'tutor'@'localhost' IDENTIFIED BY '<a long random password>';
--      GRANT ALL PRIVILEGES ON tuition.* TO 'tutor'@'localhost';
--  Safe to run again: nothing is dropped, existing rows are kept.
-- =====================================================================================

CREATE DATABASE IF NOT EXISTS tuition CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE tuition;

-- -------------------------------------------------------------------------------------
-- 1. study_plan: the roadmap, one row per topic (phase -> week/module -> topic)
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS study_plan (
    id            INT AUTO_INCREMENT PRIMARY KEY,
    sort_order    SMALLINT     NOT NULL,                 -- teaching order
    phase_no      TINYINT      NOT NULL,
    phase_name    VARCHAR(80)  NOT NULL,
    week_no       TINYINT      NOT NULL,
    module        VARCHAR(120) NOT NULL,                 -- the week's module
    topic         VARCHAR(200) NOT NULL,
    kind          ENUM('lesson','project') NOT NULL DEFAULT 'lesson',
    est_days      TINYINT      NOT NULL DEFAULT 1,
    resume_skill  VARCHAR(80)  NULL,                     -- added to the resume when this topic's quiz is passed
    resume_group  VARCHAR(40)  NULL,                     -- the resume skills line it goes on
    status        ENUM('pending','in_progress','completed') NOT NULL DEFAULT 'pending',
    started_at    DATETIME     NULL,
    completed_at  DATETIME     NULL,
    completed_by  ENUM('quiz','manual') NULL,            -- 'quiz' = verified by a passed quiz
    UNIQUE KEY uq_plan_order (sort_order),
    KEY ix_plan_status (status)
) ENGINE=InnoDB;

-- -------------------------------------------------------------------------------------
-- 2. daily_logs: what was studied each day (one row per day and topic)
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS daily_logs (
    id             INT AUTO_INCREMENT PRIMARY KEY,
    log_date       DATE         NOT NULL,
    topic_id       INT          NOT NULL,
    topic_learned  VARCHAR(200) NOT NULL,
    summary_notes  TEXT         NULL,                    -- 5-bullet recap written by the tutor
    doubts_asked   TEXT         NULL,                    -- your questions that day, one per line
    doubts_count   SMALLINT     NOT NULL DEFAULT 0,
    messages_count SMALLINT     NOT NULL DEFAULT 0,
    minutes_spent  SMALLINT     NOT NULL DEFAULT 0,
    created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_log_day_topic (log_date, topic_id),
    KEY ix_log_date (log_date),
    CONSTRAINT fk_log_topic FOREIGN KEY (topic_id) REFERENCES study_plan(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- -------------------------------------------------------------------------------------
-- 3. quiz_scores: every quiz (a row is created when the quiz starts; scored on submit)
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS quiz_scores (
    id               INT AUTO_INCREMENT PRIMARY KEY,
    quiz_date        DATE         NOT NULL,
    topic_id         INT          NULL,
    topic            VARCHAR(200) NOT NULL,
    score            SMALLINT     NULL,                  -- NULL until submitted
    total_questions  SMALLINT     NOT NULL,
    percent          DECIMAL(5,1) AS (ROUND(100 * score / NULLIF(total_questions, 0), 1)) STORED,
    weak_areas       TEXT         NULL,                  -- concepts you missed, comma separated
    questions_json   JSON         NULL,                  -- questions, correct answers, your answers
    model            VARCHAR(60)  NULL,                  -- which AI wrote the quiz
    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    submitted_at     DATETIME     NULL,
    KEY ix_quiz_topic (topic_id),
    KEY ix_quiz_date (quiz_date),
    CONSTRAINT fk_quiz_topic FOREIGN KEY (topic_id) REFERENCES study_plan(id) ON DELETE SET NULL
) ENGINE=InnoDB;

-- -------------------------------------------------------------------------------------
-- 4. chat_messages: the tutor conversation (lessons, doubts, quiz notes)
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_messages (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    created_at  DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    role        ENUM('user','assistant','note') NOT NULL,   -- note = app event shown in the chat
    kind        ENUM('lesson','doubt','quiz','summary','chat') NOT NULL DEFAULT 'chat',
    topic_id    INT          NULL,
    content     MEDIUMTEXT   NOT NULL,
    model       VARCHAR(60)  NULL,
    tokens_in   INT          NULL,
    tokens_out  INT          NULL,
    KEY ix_chat_topic (topic_id),
    CONSTRAINT fk_chat_topic FOREIGN KEY (topic_id) REFERENCES study_plan(id) ON DELETE SET NULL
) ENGINE=InnoDB;

-- -------------------------------------------------------------------------------------
-- 5. skills_earned: skills added to your resume (the JobBot link) - full audit trail
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS skills_earned (
    id            INT AUTO_INCREMENT PRIMARY KEY,
    skill         VARCHAR(80)  NOT NULL,
    resume_group  VARCHAR(40)  NOT NULL,
    topic_id      INT          NULL,
    quiz_id       INT          NULL,
    quiz_percent  DECIMAL(5,1) NULL,
    status        ENUM('added','already_listed','undone','failed') NOT NULL,
    note          VARCHAR(255) NULL,
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_skill (skill),
    CONSTRAINT fk_skill_topic FOREIGN KEY (topic_id) REFERENCES study_plan(id) ON DELETE SET NULL
) ENGINE=InnoDB;

-- -------------------------------------------------------------------------------------
-- 6. topic_videos: YouTube tutorials picked for each topic (English + Hindi), watched marks
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS topic_videos (
    id            INT AUTO_INCREMENT PRIMARY KEY,
    topic_id      INT          NOT NULL,
    video_id      VARCHAR(16)  NOT NULL,
    title         VARCHAR(255) NOT NULL,
    channel       VARCHAR(120) NULL,
    duration_sec  INT          NULL,
    views         BIGINT       NULL,
    published     VARCHAR(40)  NULL,
    lang          ENUM('en','hi') NOT NULL DEFAULT 'en',
    rank_no       TINYINT      NOT NULL DEFAULT 1,
    trusted       TINYINT(1)   NOT NULL DEFAULT 0,
    fetched_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    watched_at    DATETIME     NULL,
    hidden        TINYINT(1)   NOT NULL DEFAULT 0,
    UNIQUE KEY uq_topic_video (topic_id, video_id),
    KEY idx_video_topic (topic_id, lang, rank_no),
    CONSTRAINT fk_video_topic FOREIGN KEY (topic_id) REFERENCES study_plan(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- -------------------------------------------------------------------------------------
-- Views used for "memory & context injection" (read at the start of every tutor reply)
-- -------------------------------------------------------------------------------------
CREATE OR REPLACE SQL SECURITY INVOKER VIEW v_current_topic AS
    SELECT * FROM study_plan
    WHERE status <> 'completed'
    ORDER BY (status = 'in_progress') DESC, sort_order
    LIMIT 1;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW v_progress AS
    SELECT
        (SELECT COUNT(*) FROM study_plan)                                       AS topics_total,
        (SELECT COUNT(*) FROM study_plan WHERE status = 'completed')            AS topics_done,
        (SELECT COUNT(*) FROM quiz_scores WHERE submitted_at IS NOT NULL)       AS quizzes_taken,
        (SELECT ROUND(AVG(percent), 1) FROM quiz_scores
          WHERE submitted_at IS NOT NULL)                                       AS avg_quiz_percent,
        (SELECT COUNT(DISTINCT log_date) FROM daily_logs)                       AS study_days,
        (SELECT COALESCE(SUM(minutes_spent), 0) FROM daily_logs)                AS minutes_total;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW v_recent_quizzes AS
    SELECT id, quiz_date, topic_id, topic, score, total_questions, percent, weak_areas, submitted_at
    FROM quiz_scores
    WHERE submitted_at IS NOT NULL
    ORDER BY submitted_at DESC
    LIMIT 10;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW v_phase_progress AS
    SELECT phase_no, phase_name,
           COUNT(*)                                    AS topics_total,
           SUM(status = 'completed')                   AS topics_done,
           MIN(week_no)                                AS first_week,
           MAX(week_no)                                AS last_week
    FROM study_plan
    GROUP BY phase_no, phase_name
    ORDER BY phase_no;
