---
name: programbench
description: Autonomous coding agent for an isolated ProgramBench cleanroom task
tools:
  - Read
  - Write
  - Edit
  - Grep
  - Glob
  - Bash
  - TaskList
  - TaskOutput
  - TaskStop
  - ReadMediaFile
  - TodoList
  - Agent
  - AgentSwarm
subagents:
  - coder
  - explore
  - plan
---

${base_prompt}
