#!/usr/bin/env escript
%%! +S 2:2
-mode(compile).
-include_lib("amqp_client/include/amqp_client.hrl").

main(_) ->
    {ok, _} = application:ensure_all_started(amqp_client),
    <<"celestia.private.smoke">> = env("RABBITMQ_PRIVATE_QUEUE"),
    Vhost = env("RABBITMQ_VHOST"),
    Public = connect(Vhost, "RABBITMQ_USER", "RABBITMQ_PASSWORD"),
    Private = connect(Vhost, "RABBITMQ_PRIVATE_USER", "RABBITMQ_PRIVATE_PASSWORD"),
    try
        case os:getenv("RABBITMQ_PUBLIC_SHARDS") of
            "infra.auth-api,infra.reporting" -> addressed_inboxes(Public);
            _ -> ok
        end,
        public_roundtrip(Public),
        private_roundtrip(Private),
        denied(Public, fun(Channel) ->
            publish(Channel, <<"celestia.private">>, <<"celestia.private.smoke">>, <<"denied">>)
        end),
        denied(Public, fun(Channel) ->
            publish(Channel, <<"celestia.public">>, <<"celestia.private.smoke">>, <<"denied">>)
        end),
        denied(Public, fun(Channel) ->
            subscribe(Channel, <<"celestia.private.smoke">>)
        end),
        denied(Private, fun(Channel) ->
            publish(Channel, <<"celestia.private">>, <<"celestia.private.other">>, <<"denied">>)
        end),
        denied(Private, fun(Channel) ->
            publish(Channel, <<"celestia.public">>, <<"celestia.public.smoke">>, <<"denied">>)
        end),
        io:format("AMQP public/private round trips and five ACL denials verified.~n")
    after
        amqp_connection:close(Public),
        amqp_connection:close(Private)
    end.

env(Name) ->
    Value = os:getenv(Name),
    true = is_list(Value),
    unicode:characters_to_binary(Value).

connect(Vhost, Username, Password) ->
    {ok, Connection} = amqp_connection:start(#amqp_params_network{
        username = env(Username), password = env(Password), virtual_host = Vhost,
        host = "127.0.0.1", port = 5672, connection_timeout = 5000
    }),
    Connection.

public_roundtrip(Connection) ->
    {ok, Channel} = amqp_connection:open_channel(Connection),
    Suffix = binary:encode_hex(crypto:strong_rand_bytes(12), lowercase),
    Queue = <<"celestia.public.smoke-", Suffix/binary>>,
    #'queue.declare_ok'{} = amqp_channel:call(Channel, #'queue.declare'{
        queue = Queue, exclusive = true, auto_delete = true
    }),
    #'queue.bind_ok'{} = amqp_channel:call(Channel, #'queue.bind'{
        queue = Queue, exchange = <<"celestia.public">>, routing_key = <<"celestia.public.#">>
    }),
    roundtrip(Channel, Queue, <<"celestia.public">>, <<"celestia.public.smoke">>, Suffix),
    ok = amqp_channel:close(Channel).

addressed_inboxes(Connection) ->
    {ok, Channel} = amqp_connection:open_channel(Connection),
    Exchange = <<"celestia.public">>,
    First = <<"celestia.public.infra.auth-api">>,
    Second = <<"celestia.public.infra.reporting">>,
    A = crypto:strong_rand_bytes(16),
    B = crypto:strong_rand_bytes(16),
    publish(Channel, Exchange, First, A),
    publish(Channel, Exchange, Second, B),
    {#'basic.get_ok'{}, #amqp_msg{payload = A}} =
        amqp_channel:call(Channel, #'basic.get'{queue = First, no_ack = true}),
    {#'basic.get_ok'{}, #amqp_msg{payload = B}} =
        amqp_channel:call(Channel, #'basic.get'{queue = Second, no_ack = true}),
    #'basic.get_empty'{} = amqp_channel:call(Channel, #'basic.get'{queue = First, no_ack = true}),
    #'basic.get_empty'{} = amqp_channel:call(Channel, #'basic.get'{queue = Second, no_ack = true}),
    ok = amqp_channel:close(Channel),
    io:format("Two durable public inboxes received only their exact addressed messages.~n").

private_roundtrip(Connection) ->
    {ok, Channel} = amqp_connection:open_channel(Connection),
    Message = crypto:strong_rand_bytes(16),
    roundtrip(Channel, <<"celestia.private.smoke">>, <<"celestia.private">>,
              env("RABBITMQ_PRIVATE_ROUTING_KEY"), Message),
    ok = amqp_channel:close(Channel).

roundtrip(Channel, Queue, Exchange, Key, Payload) ->
    subscribe(Channel, Queue),
    publish(Channel, Exchange, Key, Payload),
    receive
        {#'basic.deliver'{}, #amqp_msg{payload = Payload}} -> ok
    after 5000 ->
        error(message_not_delivered)
    end.

subscribe(Channel, Queue) ->
    #'basic.consume_ok'{} = amqp_channel:subscribe(Channel, #'basic.consume'{queue = Queue, no_ack = true}, self()).

publish(Channel, Exchange, Key, Payload) ->
    #'confirm.select_ok'{} = amqp_channel:call(Channel, #'confirm.select'{}),
    ok = amqp_channel:cast(Channel, #'basic.publish'{exchange = Exchange, routing_key = Key}, #amqp_msg{payload = Payload}),
    true = amqp_channel:wait_for_confirms(Channel, {5, second}).

denied(Connection, Operation) ->
    {ok, Channel} = amqp_connection:open_channel(Connection),
    Reference = erlang:monitor(process, Channel),
    try Operation(Channel) catch _:_ -> ok end,
    receive
        {'DOWN', Reference, process, Channel, Reason} -> true = access_refused(Reason)
    after 5000 ->
        error(expected_access_refused)
    end.

access_refused({server_initiated_close, 403, _}) -> true;
access_refused(Reason) when is_tuple(Reason) -> lists:any(fun access_refused/1, tuple_to_list(Reason));
access_refused(_) -> false.
