import { defineRailway, github, project, service } from "railway/iac";
// This repository manages only its own resources in the environment. Other
// repositories export their own partial name.
// See https://docs.railway.com/infrastructure-as-code#multi-repo-projects
export const partial = "jiva-api";
export default defineRailway(() => {
  const jivaApi = service("jiva-api", {
    source: github("janprince/jiva-api", { branch: "staging", checkSuites: false }),
    build: { buildEnvironment: "V3", builder: "RAILPACK" },
    start: "gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --access-logfile -",
    preDeploy: "python manage.py migrate --no-input",
    replicas: { "iad": 1 },
  });

  // "Remind me" pushes for events starting soon. Same code as the API; it runs,
  // sends what is due and exits. No migrate here: the API's deploy does that.
  // Its variables are references to jiva-api's, set outside this file.
  const reminders = service("jiva-reminders", {
    source: github("janprince/jiva-api", { branch: "staging", checkSuites: false }),
    build: { buildEnvironment: "V3", builder: "RAILPACK" },
    start: "python manage.py send_event_reminders",
    deploy: { cronSchedule: "*/5 * * * *", restartPolicyType: "NEVER" },
    replicas: { "iad": 1 },
  });

  return project("jiva-api", {
    variables: { managed: false },
    resources: [jivaApi, reminders],
  });
});
