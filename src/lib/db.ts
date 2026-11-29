import { neon } from "@neondatabase/serverless";

export type DbSource = "neon" | "pglite";

export function databaseUrl(): string | null {
  const raw = process.env.DATABASE_URL?.trim();
  return raw || null;
}

export const dbSource: DbSource = databaseUrl() ? "neon" : "pglite";

export type Sql = {
  <T = Record<string, unknown>>(
    strings: TemplateStringsArray,
    ...values: unknown[]
  ): Promise<T[]>;
  query<T = Record<string, unknown>>(text: string, params?: unknown[]): Promise<T[]>;
};

const globalRef = globalThis as typeof globalThis & {
  __cardcropSqlPromise?: Promise<Sql>;
  __cardcropPglite?: Promise<import("@electric-sql/pglite").PGlite>;
};

function toSql(run: <T>(text: string, params: unknown[]) => Promise<T[]>): Sql {
  const sql = (async <T = Record<string, unknown>>(
    strings: TemplateStringsArray,
    ...values: unknown[]
  ): Promise<T[]> => {
    let text = strings[0] ?? "";
    for (let i = 0; i < values.length; i += 1) text += `$${i + 1}${strings[i + 1] ?? ""}`;
    return run<T>(text, values);
  }) as Sql;
  sql.query = <T = Record<string, unknown>>(text: string, params: unknown[] = []) =>
    run<T>(text, params);
  return sql;
}

async function createNeonSql(): Promise<Sql> {
  const url = databaseUrl();
  if (!url) throw new Error("DATABASE_URL is not set");
  const query = neon(url);
  return toSql(async <T>(text: string, params: unknown[]) => {
    const rows = await query.query(text, params);
    return rows as T[];
  });
}

async function createPgliteSql(): Promise<Sql> {
  globalRef.__cardcropPglite ??= (async () => {
    const { PGlite } = await import("@electric-sql/pglite");
    const pg = new PGlite();
    await pg.waitReady;
    return pg;
  })().catch((error) => {
    globalRef.__cardcropPglite = undefined;
    throw error;
  });
  const pg = await globalRef.__cardcropPglite;
  return toSql(async <T>(text: string, params: unknown[]) => {
    const result = await pg.query<T>(text, params);
    return result.rows;
  });
}

export function getSql(): Promise<Sql> {
  if (typeof window !== "undefined") {
    throw new Error("@/lib/db is server-only");
  }
  globalRef.__cardcropSqlPromise ??= (dbSource === "neon" ? createNeonSql() : createPgliteSql()).catch(
    (error) => {
      globalRef.__cardcropSqlPromise = undefined;
      throw error;
    },
  );
  return globalRef.__cardcropSqlPromise;
}

export async function ensureSchema(): Promise<void> {
  const sql = await getSql();
  await sql`
    create table if not exists cards (
      id text primary key,
      owner_id text,
      filename text not null,
      player text,
      set_name text,
      manufacturer text,
      year integer,
      number text,
      parallel text,
      side text,
      workspace text,
      width integer,
      height integer,
      output_width integer,
      output_height integer,
      blob_url text,
      status text not null default 'completed',
      metadata jsonb,
      created_at timestamptz not null default now()
    )
  `;
  await sql`create index if not exists cards_created_at_idx on cards (created_at desc)`;
  await sql`
    create table if not exists batches (
      id text primary key,
      owner_id text,
      file_count integer not null,
      status text not null,
      metadata jsonb,
      created_at timestamptz not null default now()
    )
  `;
  await sql`
    create table if not exists audit_logs (
      id bigserial primary key,
      action text not null,
      entity_type text,
      entity_id text,
      metadata jsonb,
      created_at timestamptz not null default now()
    )
  `;
}

export async function writeAudit(
  action: string,
  entityType: string,
  entityId: string,
  metadata: unknown,
): Promise<void> {
  const sql = await getSql();
  await ensureSchema();
  await sql`
    insert into audit_logs (action, entity_type, entity_id, metadata)
    values (${action}, ${entityType}, ${entityId}, ${JSON.stringify(metadata)}::jsonb)
  `;
}
