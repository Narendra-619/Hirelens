-- 006_round3_question_bank.sql: Expanded Round 3 HR question bank
-- Run in Supabase Dashboard -> SQL Editor (after 004_round3_proctoring.sql).
-- Idempotent: re-running refreshes prompt text without duplicating rows.
--
-- Questions are shared across roles by default (role_id is null). To scope one
-- to a single job role, set role_id; the API prefers role-scoped rows for that
-- role and ignores role-scoped rows belonging to other roles.
--
-- How many a candidate sees: one fixed practice question plus five scored ones,
-- one per category (intro, behavioral, situational, culture, goals). The five
-- are drawn deterministically from the active rows seeded by application, so
-- candidates for the same role get different sets. The draw is frozen in the
-- attempt details at start; deactivating a question (is_active = false) or
-- adding new ones with stable ids only changes draws for future attempts.

create table if not exists public.hr_questions (
    id text primary key,
    role_id uuid references public.job_roles(id) on delete set null,
    category text not null default 'behavioral'
        check (category in ('intro', 'behavioral', 'situational', 'culture', 'goals', 'practice')),
    prompt text not null,
    default_duration_sec integer not null default 90,
    rubric_criteria jsonb not null default '{}'::jsonb,
    order_index integer not null default 0,
    is_active boolean not null default true,
    created_at timestamptz not null default now()
);

create index if not exists idx_hr_questions_role on public.hr_questions(role_id, order_index);
create index if not exists idx_hr_questions_category on public.hr_questions(category) where is_active;

insert into public.hr_questions (id, category, prompt, default_duration_sec, order_index, is_active)
values
    ('q0', 'practice', 'Please introduce yourself briefly and explain what excites you about this role. (Practice question - unscored)', 60, 0, true),
    ('q0_2', 'practice', 'Tell us briefly what you enjoy working on outside of work or about a tech project you recently built. (Practice question - unscored)', 60, 1, true),
    ('q0_3', 'practice', 'Describe the room you are sitting in and confirm that you can hear the interview screen clearly. (Practice question - unscored)', 60, 2, true),
    ('q1', 'intro', 'Give a 90-second professional overview of your background, key strengths, and what sets you apart.', 90, 0, true),
    ('q1_2', 'intro', 'Walk us through your professional journey, highlighting the pivotal projects and achievements that prepared you for this role.', 90, 1, true),
    ('q1_3', 'intro', 'Summarize your career progression, your strongest engineering domain, and the unique perspective you bring to our team.', 90, 2, true),
    ('q1_4', 'intro', 'Take us through the project you are most proud of: the problem, your specific role, and the measurable result.', 90, 3, true),
    ('q1_5', 'intro', 'Which of your skills would a teammate call your strongest, and which one are you actively working to improve?', 90, 4, true),
    ('q1_6', 'intro', 'Describe the kind of work you do best, and give a concrete example that shows it.', 90, 5, true),
    ('q1_7', 'intro', 'Which part of your experience so far has prepared you best for the responsibilities in this role, and why?', 90, 6, true),
    ('q1_8', 'intro', 'Beyond your job title, what capability do you bring to a team that is not obvious from your resume?', 90, 7, true),
    ('q1_9', 'intro', 'Tell us about a skill you taught yourself recently and how you applied it at work.', 90, 8, true),
    ('q1_10', 'intro', 'Summarize the impact you have had in your current or most recent role in two or three concrete outcomes.', 90, 9, true),
    ('q2', 'behavioral', 'Describe a challenging project or conflict you faced in a team. What was the situation, your specific role, and the outcome?', 90, 0, true),
    ('q2_2', 'behavioral', 'Tell me about a time you had a strong technical disagreement with a colleague or lead. How did you navigate the discussion and find consensus?', 90, 1, true),
    ('q2_3', 'behavioral', 'Describe a situation where a cross-functional project faced unexpected friction. How did you foster collaboration and keep delivery on track?', 90, 2, true),
    ('q2_4', 'behavioral', 'Tell me about a time you had to push back on a deadline or a scope change. How did you raise it, and what happened?', 90, 3, true),
    ('q2_5', 'behavioral', 'Describe a time you had to give difficult feedback to a teammate. How did you approach it and what was the result?', 90, 4, true),
    ('q2_6', 'behavioral', 'Tell me about a time you took ownership of a problem that nobody had assigned to you.', 90, 5, true),
    ('q2_7', 'behavioral', 'Describe a decision you had to make with incomplete information. What did you do, and how did it turn out?', 90, 6, true),
    ('q2_8', 'behavioral', 'Tell me about a time you worked with someone whose working style differed sharply from yours.', 90, 7, true),
    ('q2_9', 'behavioral', 'Describe a project you were part of that failed or was cancelled. What was your part in it and what did you take away?', 90, 8, true),
    ('q2_10', 'behavioral', 'Tell me about a time you had to learn a new tool, domain or codebase under real time pressure.', 90, 9, true),
    ('q3', 'situational', 'Tell me about a time you had to deliver on tight deadlines with ambiguous requirements. How did you prioritize and execute?', 90, 0, true),
    ('q3_2', 'situational', 'How do you handle unexpected system outages or urgent blockers while managing existing committed sprint deadlines?', 90, 1, true),
    ('q3_3', 'situational', 'If you inherited a critical legacy service with minimal documentation and frequent errors, what would be your step-by-step remediation approach?', 90, 2, true),
    ('q3_4', 'situational', 'You notice a colleague is repeatedly missing commitments that affect your work. What do you do, and in what order?', 90, 3, true),
    ('q3_5', 'situational', 'A stakeholder asks for a feature you believe will harm users. How do you respond?', 90, 4, true),
    ('q3_6', 'situational', 'You are asked to estimate work you have never done before. How do you build the estimate and what do you commit to?', 90, 5, true),
    ('q3_7', 'situational', 'Halfway through a project you realize the chosen approach will not meet the requirement. What are your next steps?', 90, 6, true),
    ('q3_8', 'situational', 'You have two urgent tasks and capacity for only one. How do you decide and how do you communicate the decision?', 90, 7, true),
    ('q3_9', 'situational', 'A new joiner on your team is struggling in their first month. What would you do?', 90, 8, true),
    ('q3_10', 'situational', 'You discover a mistake of yours has already reached production. Walk me through the next hour.', 90, 9, true),
    ('q4', 'culture', 'Describe a situation where you made a mistake or experienced technical failure. What did you learn and how did you adapt?', 90, 0, true),
    ('q4_2', 'culture', 'Can you share an instance where you received critical constructive feedback from leadership or peers? How did you respond and improve?', 90, 1, true),
    ('q4_3', 'culture', 'Tell me about a time an initiative or architectural approach you advocated for did not work out as planned. What was your takeaway?', 90, 2, true),
    ('q4_4', 'culture', 'What does a healthy working relationship with a manager look like to you? Give an example from your own experience.', 90, 3, true),
    ('q4_5', 'culture', 'Tell me about a time you disagreed with a decision that was made anyway. How did you handle it once it was final?', 90, 4, true),
    ('q4_6', 'culture', 'What feedback has been hardest for you to hear, and what did you actually change because of it?', 90, 5, true),
    ('q4_7', 'culture', 'Describe a time you helped a teammate succeed at something that was not your responsibility.', 90, 6, true),
    ('q4_8', 'culture', 'How do you keep quality high when a team is under pressure? Give a concrete example.', 90, 7, true),
    ('q4_9', 'culture', 'Tell me about a time you changed your mind because of new evidence. What convinced you?', 90, 8, true),
    ('q4_10', 'culture', 'What behavior from colleagues do you find hardest to work with, and how do you handle it when it appears?', 90, 9, true),
    ('q5', 'goals', 'Where do you see your career heading in the next 2-3 years, and how does this role align with your personal growth?', 90, 0, true),
    ('q5_2', 'goals', 'What kind of team environment and engineering culture brings out your best work, and what are your key professional aspirations for the coming years?', 90, 1, true),
    ('q5_3', 'goals', 'What new technical domains or leadership responsibilities are you most excited to tackle in this position over the next 12 to 24 months?', 90, 2, true),
    ('q5_4', 'goals', 'What are you looking for in your next role that your current one does not offer?', 90, 3, true),
    ('q5_5', 'goals', 'Which part of this job would be the biggest stretch for you, and how would you close that gap?', 90, 4, true),
    ('q5_6', 'goals', 'How do you decide whether to go deeper in your current specialism or broaden into a new one?', 90, 5, true),
    ('q5_7', 'goals', 'Describe something you want to be measurably better at twelve months from now, and how you would measure it.', 90, 6, true),
    ('q5_8', 'goals', 'What kind of problem would you be happy to spend the next few years working on?', 90, 7, true),
    ('q5_9', 'goals', 'If you joined us, what would you want to have accomplished by the end of your first year?', 90, 8, true),
    ('q5_10', 'goals', 'Looking back at your career, what trade-off did you deliberately make, and would you make it again?', 90, 9, true)
on conflict (id) do update
set category = excluded.category,
    prompt = excluded.prompt,
    default_duration_sec = excluded.default_duration_sec,
    order_index = excluded.order_index,
    is_active = excluded.is_active;
