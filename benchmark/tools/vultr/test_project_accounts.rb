require 'minitest/autorun'
require 'net/http'
require 'open3'
require 'json'
require_relative 'project_accounts'

class ProjectAccountsTest < Minitest::Test
  Response = Struct.new(:code, :body)
  Status = Struct.new(:success?)

  def setup
    @users = {}
    @issued = {}
  end

  def register(name)
    id = @users.size + 10
    @users[id] = { 'id' => id, 'username' => name, 'state' => 'active', 'can_create_group' => true }
    id
  end

  def command(*args)
    if @side == 'ce'
      assert_equal %w[/opt/gitlab/bin/gitlab-rails runner -], args.take(3)
      return ["operator\n", '', Status.new(true)]
    end
    env, binary, action, name = args
    assert_equal %w[/inputs/forge-server create-user], [binary, action]
    assert_match %r{\Apostgres://bench:.*@127.0.0.1:18452/postgres}, env.fetch('DATABASE_URL')
    id = register(name)
    @issued["actor-#{id}"] = id
    ["actor-#{id}\n", '', Status.new(!@conflict)]
  end

  def exchange(req)
    key = req['Private-Token']
    case [req.method, req.path]
    when ['GET', '/api/v4/user']
      user = @users.fetch(@issued.fetch(key)).merge(@override || {})
      [200, user]
    when ['POST', '/api/v4/users']
      assert_equal 'operator', key
      body = JSON.parse(req.body)
      assert_equal true, body.fetch('skip_confirmation')
      id = register(body.fetch('username'))
      @users[id]['confirmed_at'] = '2026-01-01T00:00:00Z'
      [@conflict ? 409 : 201, @users[id]]
    when ['DELETE', '/api/v4/personal_access_tokens/self']
      @revoked = true
      assert_equal 'operator', key
      [204, nil]
    else
      assert_equal 'operator', key
      assert_equal 'POST', req.method
      assert_equal ['api'], JSON.parse(req.body).fetch('scopes')
      id = Integer(req.path.match(%r{\A/api/v4/users/(\d+)/personal_access_tokens\z})[1])
      @issued["actor-#{id}"] = id
      [201, { 'token' => "actor-#{id}" }]
    end
  end

  def request(req)
    code, body = exchange(req)
    Response.new(code.to_s, body && JSON.generate(body))
  end

  def provision(side)
    @side = side
    http = lambda do |*args|
      assert_equal ['127.0.0.1', side == 'ce' ? 8080 : 18450, nil], args
      self
    end
    File.stub(:binread, 'a' * 48) do
      Open3.stub(:capture3, method(:command)) do
        Net::HTTP.stub(:new, http) { ProjectAccounts.create(side) }
      end
    end
  end

  def test_three_distinct_non_admins_per_side
    %w[ce forge].each do |side|
      tokens = provision(side)
      assert @revoked if side == 'ce'
      assert_equal %w[developer owner reporter], tokens.keys.sort
      assert_equal 3, tokens.values.uniq.size
      tokens.each { |role, key| assert @users.fetch(@issued.fetch(key))['username'].end_with?(role) }
    end
    assert_equal 6, @users.size
  end

  def test_refuses_to_reuse_an_account
    @conflict = true
    %w[ce forge].each { |side| assert_raises(RuntimeError) { provision(side) } }
  end

  def test_rejects_unexpected_destinations
    Net::HTTP.stub(:new, ->(*) { flunk 'unexpected HTTP client' }) do
      %w[https://example.invalid //example.invalid].each do |url|
        assert_raises(RuntimeError) { ProjectAccounts.request('ce', 'fake', 'GET', url) }
      end
      assert_raises(KeyError) { ProjectAccounts.request('other', 'fake', 'GET', '/user') }
    end
  end

  def test_rejects_mismatched_or_privileged_identities
    %w[ce forge].each do |side|
      [{ 'username' => 'other' }, { 'is_admin' => true }, { 'id' => 0 },
       { 'can_create_group' => false }].each do |change|
        @override = change
        assert_raises(RuntimeError) { provision(side) }
      end
    end
    @override = { 'id' => 999 }
    %w[ce forge].each { |side| assert_raises(RuntimeError) { provision(side) } }
  end

  def test_rejects_unconfirmed_ce_account
    @override = { 'confirmed_at' => nil }
    assert_raises(RuntimeError) { provision('ce') }
  end
end
