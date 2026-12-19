# SUSCopts Portal connector

A small remote MCP server that lets Claude look up St. Verena members in the
SUSCopts Portal and make confirmed edits to their records. It runs on Render,
the same way the Breeze connector does.

Your login is never in the code. The server logs in to SUSCopts on your behalf
using values stored only in Render.

## What's already done

- Church id (88) and the Basic key are filled in for you in `render.yaml`.
- A connector secret has been generated: paste this when Render asks for
  `CONNECTOR_SECRET`:

      5MJGGbYIN2NEldlickWcBpRIlI7tdOElXpwY_G5c-f8

## What it can do once live

- `find_member("Mina Saad")` — search the congregation, returns ids + birthdays
- `get_member(123)` — read one member's directory info
- `update_member(...)` — change one field, always previewed before it saves

## Deploy to Render

1. Put these four files in a GitHub repo.
2. Render > **New > Blueprint** (or **Web Service**), pick that repo. Free plan.
3. When prompted, fill in only these three:

   | Variable | What to put |
   |---|---|
   | `SUSCOPTS_EMAIL` | The email you use to log in to the SUSCopts portal |
   | `SUSCOPTS_PASSWORD` | Your SUSCopts portal password |
   | `CONNECTOR_SECRET` | The generated secret above |

4. Deploy. Your MCP URL will be `https://<your-service>.onrender.com/mcp`.

## Connect it to Claude

Add a custom connector with that URL and a header
`X-Connector-Secret` set to the connector secret above. Then ask Claude to run
`find_member` with your own name. A list coming back means it works.

## If the login fails

The only unverified piece is the Basic key. If `find_member` reports a login
problem, the diocese developers can give you the current Basic key, and you
paste it into Render as `SUSCOPTS_BASIC`. Nothing else should need to change.
