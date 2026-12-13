---
triggers:
  - provider: schedule
    event: cron_fired
    schedule:
      name: weekly
      cron: "0 9 * * 1"
---
Reply with the single word: tock. Then finish the task.
