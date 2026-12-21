// Run with: node --test datavault/tests/js/*.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(
  new URL(
    "../../datavault/doctype/datavault_entry/datavault_entry.js",
    import.meta.url
  ),
  "utf8"
);
const VALUE_DOCTYPES = {
  username: "Username Datavault",
  password: "Password Datavault",
};
const PASSWORD_ID = "0123456789abcdef0123456789abcdef";

// Loads the form script against a small stand-in for Frappe's client API.
function openForm(doc, { isNew = true, records = {} } = {}) {
  const resolved = [];
  let handlers;
  const metadata = {
    types: { USERNAME_PASSWORD: ["username", "password"] },
    optional_fields: [],
    fields: Object.entries(VALUE_DOCTYPES).map(([fieldname, doctype]) => ({
      fieldname,
      doctype,
    })),
  };
  const frappe = {
    provide: () => {},
    datavault: {},
    msgprint: () => {},
    ui: { form: { on: (_doctype, events) => (handlers = events) } },
    db: {
      get_value: async (doctype, filters) => ({
        message: records[doctype]?.includes(filters.name)
          ? { name: filters.name }
          : {},
      }),
    },
    call({ method, args, callback }) {
      if (method.endsWith("get_form_metadata"))
        return callback({ message: metadata });
      resolved.push(args);
      callback({
        message: {
          name: args.link_name || `NEW-${args.value}`,
          grant: "grant",
        },
      });
    },
  };
  const inputs = {};
  const fields_dict = {};
  for (const fieldname of Object.keys(VALUE_DOCTYPES)) {
    const events = {};
    const data = {};
    inputs[fieldname] = {
      text: doc[fieldname] ?? "",
      type(text) {
        this.text = text;
        doc[fieldname] = text;
        events["input.datavault"]();
      },
    };
    const $input = {
      length: 1,
      data: (key, value) =>
        value === undefined ? data[key] : (data[key] = value),
      on: (name, handler) => (events[name] = handler),
      val: () => inputs[fieldname].text,
    };
    fields_dict[fieldname] = {
      $input,
      get_input_value: () => inputs[fieldname].text,
    };
  }
  const frm = {
    doc,
    fields_dict,
    is_new: () => isNew,
    set_df_property: () => {},
    toggle_display: () => {},
    refresh_fields: () => {},
    set_value: async (fieldname, value) => {
      doc[fieldname] = value;
    },
  };
  vm.runInNewContext(source, { frappe, __: (text) => text, setTimeout });
  return {
    doc,
    inputs,
    resolved,
    async ready() {
      handlers.setup(frm);
      handlers.refresh(frm);
      await new Promise((resolve) => setTimeout(resolve, 0));
      return this;
    },
    save: () => handlers.before_save(frm),
  };
}

test("typed text is sent with the Entry and creates nothing beforehand", async () => {
  const form = await openForm({ type: "USERNAME_PASSWORD" }).ready();
  form.inputs.username.type("alice");
  form.inputs.password.type("  p<b>ss  ");
  await form.save();
  assert.deepEqual(form.resolved, []);
  assert.equal(form.doc.username, "alice");
  assert.equal(form.doc.password, "  p<b>ss  ");
  assert.equal(form.doc.__datavault_resolution_grants, undefined);
});

test("duplicating an Entry keeps its password record, not the record's ID as text", async () => {
  const form = await openForm(
    { type: "USERNAME_PASSWORD", username: "alice", password: PASSWORD_ID },
    {
      records: {
        "Password Datavault": [PASSWORD_ID],
        "Username Datavault": ["alice"],
      },
    }
  ).ready();
  await form.save();
  assert.deepEqual(
    form.resolved.map((args) => [args.doctype, args.link_name, args.value]),
    [
      ["Username Datavault", "alice", undefined],
      ["Password Datavault", PASSWORD_ID, undefined],
    ]
  );
  assert.deepEqual(
    { ...form.doc.__datavault_resolution_grants },
    { username: "grant", password: "grant" }
  );
});

test("prefilled text that names no record is still a raw value", async () => {
  const form = await openForm({
    type: "USERNAME_PASSWORD",
    username: "new-user",
  }).ready();
  await form.save();
  assert.deepEqual(form.resolved, []);
  assert.equal(form.doc.username, "new-user");
});

test("an untouched saved Entry keeps its Links", async () => {
  const form = await openForm(
    {
      name: "DER-1",
      type: "USERNAME_PASSWORD",
      username: "alice",
      password: PASSWORD_ID,
    },
    { isNew: false }
  ).ready();
  await form.save();
  assert.deepEqual(
    form.resolved.map((args) => args.link_name),
    ["alice", PASSWORD_ID]
  );
});

test("text typed over a stored Link with the same name is resolved as text", async () => {
  const form = await openForm(
    {
      name: "DER-1",
      type: "USERNAME_PASSWORD",
      username: "alice",
      password: PASSWORD_ID,
    },
    { isNew: false }
  ).ready();
  form.inputs.password.type(PASSWORD_ID);
  await form.save();
  const password = form.resolved.find(
    (args) => args.doctype === "Password Datavault"
  );
  assert.equal(password.value, PASSWORD_ID);
  assert.equal(password.link_name, undefined);
});
