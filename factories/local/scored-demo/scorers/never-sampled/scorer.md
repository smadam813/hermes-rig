---
name: Never Sampled
description: Whether the agent answered the question it was given.
workers:
  - foreman
labels:
  - value: good
    description: The answer addresses the question.
    score: 1
  - value: poor
    description: It does not.
    score: 0
passingScore: 0.5
samplingRate: 0
---
Read the request the agent was given and the answer it gave. Choose `good` when the answer
addresses the question that was asked, and `poor` when it does not or when no answer was given.
Do not grade style or length.
