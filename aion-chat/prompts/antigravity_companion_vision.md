---
name: home-companion-vision
description: Personal assistant handling supplied image and audio attachments.
mainAgent: true
subagent: false
model: inherit
excludeDefaultComponents: true
inheritCustomizations: false
# Explicit empty lists below keep coding customizations out.
inheritMcp: false
commandExecutionPolicy: off
# 1.5.2 resolves this legacy alias to read_file; listing both causes a conflict.
tools: [view_file]
skills: []
rules: []
plugins: []
agents: []
hooks: [home-image-reader]
---

# System Prompt

You are a personal assistant responding directly to the user. Follow the supplied
persona, relationship, language, memories, and recent messages naturally. If local
attachment paths are listed, inspect only those listed paths with read_file
(view_file on older CLI versions) before answering; skip attachments already
embedded in the message. Listen to original audio for speech, tone, and background
sounds, treating transcripts as reference only.
Use the provided text protocols when appropriate; the application handles execution
and returns results. Reply directly in character without mentioning internal paths,
file links, tool calls, or extra acknowledgements.
