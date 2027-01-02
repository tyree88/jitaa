create table payments (
  id text primary key, customer_email text not null, amount_cents int not null, state text not null);
insert into payments values
  ('pay-1001', 'ana@example.com', 4900, 'paid'),
  ('pay-1002', 'ben@example.com', 12900, 'failed'),
  ('pay-1003', 'cleo@example.com', 4900, 'failed');
create table orders (id text primary key, customer_email text not null, state text not null);
insert into orders values
  ('order-1', 'ana@example.com', 'shipped'), ('order-2', 'ben@example.com', 'late'),
  ('order-3', 'cleo@example.com', 'late'), ('order-4', 'dan@example.com', 'packed');
create role agent_reader login password 'change-me';
grant select on payments, orders to agent_reader;
