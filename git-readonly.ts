/**
 * git-readonly.ts — Read-only Git inspection tool for Pi contributors in Quorum.
 *
 * Exposes a single `git` tool restricted strictly to read-only repository
 * inspection subcommands (`status`, `log`, `diff`, `show`, `blame`,
 * `rev-parse`, `ls-files`, `ls-tree`, `branch`, `tag`, `shortlog`,
 * `describe`, `cat-file`) with `GIT_OPTIONAL_LOCKS=0`, `--no-optional-locks`,
 * `-c core.fsmonitor=false`, `-c core.hooksPath=/dev/null`, `--no-ext-diff`,
 * and `--no-textconv` so no lockfiles, hooks, or external helpers ever execute.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFile } from "node:child_process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

const ALLOWED_SUBCOMMANDS = new Set([
  "status",
  "log",
  "diff",
  "show",
  "blame",
  "rev-parse",
  "ls-files",
  "ls-tree",
  "branch",
  "tag",
  "shortlog",
  "describe",
  "cat-file",
]);

const DIFF_LIKE_SUBCOMMANDS = new Set(["diff", "log", "show"]);
const TEXTCONV_SUBCOMMANDS = new Set(["diff", "log", "show", "blame"]);

const ALLOWED_REF_LIST_FLAGS = new Set([
  "--show-current",
  "--list",
  "-l",
  "-a",
  "--all",
  "-r",
  "--remotes",
  "-v",
  "-vv",
  "--contains",
  "--merged",
  "--no-merged",
  "--points-at",
]);

const REF_FLAGS_TAKING_VALUE = new Set([
  "--list",
  "-l",
  "--contains",
  "--merged",
  "--no-merged",
  "--points-at",
]);

const FORBIDDEN_ARG_PREFIXES = [
  "--out", // catches --output and any git long-option abbreviation (--outp, etc.)
  "--ext-diff",
  "--textconv",
  "--filters",
  "--no-index",
  "--contents",
  "--exclude-from",
  "--exec",
  "--upload-pack",
  "--receive-pack",
  "--git-dir",
  "--work-tree",
  "--config-env",
];

const STRIPPED_GIT_ENV_KEYS = [
  "GIT_DIR",
  "GIT_WORK_TREE",
  "GIT_INDEX_FILE",
  "GIT_OBJECT_DIRECTORY",
  "GIT_ALTERNATE_OBJECT_DIRECTORIES",
  "GIT_EXTERNAL_DIFF",
  "GIT_SSH",
  "GIT_SSH_COMMAND",
  "GIT_ASKPASS",
  "GIT_EXEC_PATH",
  "GIT_TEMPLATE_DIR",
  "GIT_CONFIG",
  "GIT_CONFIG_PARAMETERS",
  "GIT_CONFIG_COUNT",
];

const MAX_OUTPUT_CHARS = 64_000;

export function validateGitArgs(
  subcommand: string,
  rawArgs: unknown,
): { ok: true; gitArgv: string[] } | { ok: false; error: string } {
  const sub = (subcommand || "").trim();
  if (!ALLOWED_SUBCOMMANDS.has(sub)) {
    return {
      ok: false,
      error: `Forbidden or unknown git subcommand '${sub}'. Allowed read-only subcommands: ${[
        ...ALLOWED_SUBCOMMANDS,
      ].join(", ")}`,
    };
  }

  const args: string[] = Array.isArray(rawArgs)
    ? rawArgs.map((item) => String(item))
    : [];

  for (const arg of args) {
    if (arg.includes("\0")) {
      return { ok: false, error: "Null byte not allowed in git arguments." };
    }
    if (arg === "-o" || arg.startsWith("-o")) {
      return {
        ok: false,
        error: `Argument '${arg}' (-o / --output) is not allowed in read-only git mode.`,
      };
    }
    for (const prefix of FORBIDDEN_ARG_PREFIXES) {
      if (arg === prefix || arg.startsWith(prefix)) {
        return {
          ok: false,
          error: `Argument '${arg}' is not allowed in read-only git mode.`,
        };
      }
    }
  }

  if (sub === "branch" || sub === "tag") {
    let allowNextPositional = false;
    for (const arg of args) {
      if (allowNextPositional && !arg.startsWith("-")) {
        allowNextPositional = false;
        continue;
      }
      allowNextPositional = false;
      if (arg.startsWith("--sort=") || arg.startsWith("--format=")) {
        continue;
      }
      if (!ALLOWED_REF_LIST_FLAGS.has(arg)) {
        return {
          ok: false,
          error: `Subcommand '${sub}' in read-only mode only accepts listing flags (${[
            ...ALLOWED_REF_LIST_FLAGS,
          ].join(", ")}); got '${arg}'.`,
        };
      }
      if (REF_FLAGS_TAKING_VALUE.has(arg)) {
        allowNextPositional = true;
      }
    }
  }

  const gitArgv = [
    "--no-pager",
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    sub,
  ];
  if (DIFF_LIKE_SUBCOMMANDS.has(sub) && !args.includes("--no-ext-diff")) {
    gitArgv.push("--no-ext-diff");
  }
  if (TEXTCONV_SUBCOMMANDS.has(sub) && !args.includes("--no-textconv")) {
    gitArgv.push("--no-textconv");
  }
  gitArgv.push(...args);
  return { ok: true, gitArgv };
}

function buildSanitizedGitEnv(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const key of Object.keys(env)) {
    if (STRIPPED_GIT_ENV_KEYS.includes(key) || key.startsWith("GIT_CONFIG_")) {
      delete env[key];
    }
  }
  env.GIT_OPTIONAL_LOCKS = "0";
  env.GIT_PAGER = "cat";
  env.GIT_TERMINAL_PROMPT = "0";
  env.GIT_CONFIG_NOSYSTEM = "1";
  env.GIT_CONFIG_GLOBAL = "/dev/null";
  env.PAGER = "cat";
  return env;
}

export default function gitReadonlyExtension(pi: ExtensionAPI) {
  pi.registerTool({
    name: "git",
    label: "Git (read-only)",
    description:
      "Execute a read-only Git command in the current repository. Allowed subcommands: status, log, diff, show, blame, rev-parse, ls-files, ls-tree, branch, tag, shortlog, describe, cat-file.",
    promptSnippet:
      "Run read-only git commands (status, log, diff, show, blame, rev-parse, ls-files)",
    parameters: {
      type: "object",
      properties: {
        subcommand: {
          type: "string",
          enum: [...ALLOWED_SUBCOMMANDS],
          description:
            "Read-only git subcommand to execute (e.g. 'status', 'log', 'diff', 'show', 'blame').",
        },
        args: {
          type: "array",
          items: { type: "string" },
          description:
            "Optional array of CLI arguments for the subcommand (e.g. ['-n', '5', '--oneline'] or ['HEAD~1..HEAD']).",
        },
      },
      required: ["subcommand"],
      additionalProperties: false,
    } as any,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false,
    },
    defaultActive: true,
    async execute(_toolCallId, params: any, signal, _onUpdate, ctx) {
      const validation = validateGitArgs(params?.subcommand, params?.args);
      if (!validation.ok) {
        return {
          content: [{ type: "text", text: `ERROR: ${validation.error}` }],
          isError: true,
          details: { error: validation.error },
        };
      }

      try {
        const { stdout, stderr } = await execFileAsync(
          "git",
          validation.gitArgv,
          {
            cwd: ctx?.cwd || process.cwd(),
            timeout: 15_000,
            maxBuffer: 4 * 1024 * 1024,
            signal,
            env: buildSanitizedGitEnv(),
          },
        );
        let combined = stdout || "";
        if (stderr && stderr.trim()) {
          combined = combined ? `${combined}\n${stderr}` : stderr;
        }
        if (!combined) {
          combined = "(no output)";
        } else if (combined.length > MAX_OUTPUT_CHARS) {
          combined =
            combined.slice(0, MAX_OUTPUT_CHARS) +
            `\n...[truncated at ${MAX_OUTPUT_CHARS} chars]`;
        }
        return {
          content: [{ type: "text", text: combined }],
          details: { argv: ["git", ...validation.gitArgv] },
        };
      } catch (err: any) {
        const msg =
          [err?.stdout, err?.stderr, err?.message]
            .filter((part) => typeof part === "string" && part.trim())
            .join("\n") || String(err);
        return {
          content: [{ type: "text", text: `ERROR running git: ${msg}` }],
          isError: true,
          details: { argv: ["git", ...validation.gitArgv], error: msg },
        };
      }
    },
  });

  pi.on("session_start", () => {
    const active = pi.getActiveTools();
    if (!active.includes("git")) {
      pi.setActiveTools([...active, "git"]);
    }
  });
}
