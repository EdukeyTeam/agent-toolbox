# Monitoring

Offer this after a finished research, not before. Agree on: services, how often (once or twice a day is enough for most items), how to be notified, and an end date.

The search itself needs no AI. Start an agent only when something is new:

```bash
node "<skill-dir>/scripts/shops.mjs" run <topic> --exit-code > "<topic folder>/data/latest.json"
```

Exit codes: 0 nothing new, 10 new candidates, 11 nothing new but a service failed, 1 an error.

Candidates stay new until a verdict is recorded with `seen`, so a failed agent run loses nothing.

## Schedule

- **Cron or the system's task scheduler** works with every agent. Put this in a small script in the topic's `data/` folder and schedule that:

  ```bash
  node "<skill-dir>/scripts/shops.mjs" run <topic> --exit-code > "<topic folder>/data/latest.json"
  case $? in
    10) <agent command> "Use research-shops to judge the new candidates for <topic> in <topic folder>/data/latest.json. Unattended run." ;;
    0) ;;
    *) <notify the user that monitoring needs attention> ;;
  esac
  ```

  Agent commands: `claude -p`, `agy -p`, `opencode run`. Check the agent's `--help` for how to grant only the permissions this needs.
- **The agent's own scheduler**, when it runs on this computer. A cloud schedule cannot see local files or the research window.

Allegro, Allegro Lokalnie, Amazon and Wallapop need a logged-in desktop session with the research window. On a server, monitor only services without a browser.

## Unattended rules

Never contact a seller, use the user's account or ask for a CAPTCHA to be solved at night. Report blocks in the next notification. Run the schedule once by hand, show the user the result, and tell them how to stop it.
