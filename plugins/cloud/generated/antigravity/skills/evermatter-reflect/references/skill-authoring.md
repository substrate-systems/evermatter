# Writing an owner skill

An owner skill is a `SKILL.md` page in the user's memory, in the Agent Skills format. This guide says how to shape one so that an agent loads it at the right time and reads only what it needs. Evermatter reports some departures from it, such as a page past the authoring limit, as owner findings; a finding is advice, and no write is refused because of one.

## Contents

- [One job, one description](#one-job-one-description)
- [The core page](#the-core-page)
- [Sections as files](#sections-as-files)
- [Rules and examples](#rules-and-examples)
- [Changing a skill](#changing-a-skill)

## One job, one description

Give each skill one kind of task. When two kinds of task share most of their steps, keep one skill and name the difference in a step; when they share little, write two skills.

The `description` is what the agent reads before it decides to load the skill. Say what the skill does and when it applies, in the words a user would use for that task. Keep it under 1,024 characters: a client cuts a longer one.

Put every kind of task the skill covers in the first sentence. A recall lists only that sentence, cut to the vault's summary length (200 characters by default), and a chat client that loads no skills of its own sees nothing else. A case named only in a later sentence never reaches that client, so the agent there answers without the skill.

## The core page

Keep the body of `SKILL.md` under 500 lines, the limit the Agent Skills authoring guidance sets. An agent reads the whole core every time it uses the skill, so every line costs every use.

Near the top, put a short table of the skill's sections: one row per file in `references/`, saying when to read it. The agent then reads a section only on a task that needs it.

## Sections as files

Put each section in its own file in `references/`, one level deep: `references/checks.md`, not `references/checks/basic.md`. Link each one from the core by its path relative to the skill's folder, such as `[checks](references/checks.md)`.

Start any file over 100 lines with a contents list that links its own headings, like the one at the top of this guide, so a reader sees what the file covers before reading on.

A skill that another skill's step uses is linked as a wiki link to its `SKILL` page. A file the skill bundles is linked by its relative path. The two are different.

## Rules and examples

Put the rules that every use of the skill needs in the core: the steps, their order, where results go and the standards they must meet. Put examples, long explanations and rare cases in a section file. An agent that skips a section still follows every rule.

## Changing a skill

Edit the skill in place. Evermatter keeps the page's history, so there is no need for a copy, a draft folder or a dated name. When a step failed or did not fit, revise that step.
