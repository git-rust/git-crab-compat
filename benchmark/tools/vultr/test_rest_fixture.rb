require 'minitest/autorun'
require 'tmpdir'
require_relative 'rest_fixture'

class RestFixtureTest < Minitest::Test
  TARGET = '/api/v4/projects/swap-lab%2Fsample/repository/branches/main'
  GET = ['reporter', 'GET', TARGET].freeze
  HEAD = ['anonymous', 'HEAD', TARGET].freeze
  OWNER = 'iid0123456789abowner'.freeze
  ABSENT = '0123456789abcdef0123'.freeze
  attr_accessor :open_timeout, :read_timeout, :max_retries

  def setup
    @dir = Dir.mktmpdir
    @path, @plan = %w[state plan].map { |file| File.join(@dir, file) }
    File.write(@plan, JSON.generate([GET, HEAD, ['outsider', 'GET', TARGET]]))
    @state = { 'project' => 17, 'commit' => 'a' * 40,
               'names' => { 'owner' => OWNER, 'absent' => ABSENT },
               'tokens' => { 'owner' => 'owner-key', 'reporter' => 'reader-key', 'outsider' => 'other-key' },
               'ids' => { 'owner' => 1, 'reporter' => 2, 'outsider' => 3 } }
    @side, @valid, @events = 'ce', true, []
    @response = Net::HTTPOK.new('1.1', '200', 'OK')
    @chunks = ['[', '{"name":"main"}]']
  end

  def teardown
    FileUtils.remove_entry(@dir)
  end

  def create(side)
    assert_equal @side, side
    @events << :create
    yield @seed_stage if @seed_stage && block_given?
    raise 'private seed details' if @seed_stage
    @state
  end

  def check(side, state)
    assert_equal @side, side
    assert_equal @state, state
    @events << :check
    yield @observer_stage if @observer_stage && block_given?
    raise 'private observer details' if @observer_stage
    @valid
  end

  def request(req)
    @events << :request
    @req = req
    chunks = @chunks
    @response.define_singleton_method(:read_body) { |&block| chunks.each(&block) }
    yield @response
  end

  def invoke(*args, failure: nil)
    client = lambda do |*params|
      assert_equal ['127.0.0.1', @side == 'ce' ? 8080 : 18450, nil], params
      self
    end
    instance = RestFixture.new(@side, self, self, path: @path, plan: @plan)
    out, err = capture_io do
      Net::HTTP.stub(:new, client) do
        if failure
          refute assert_raises(SystemExit) { instance.cli(*args) }.success?
        else
          instance.cli(*args)
        end
      end
    end
    assert_equal(failure ? "#{failure}\n" : '', err)
    assert_empty out if failure
    out
  end

  def test_seed_read_finish_and_exact_header_observations
    assert_equal @state.slice('project', 'commit'), JSON.parse(invoke('seed'))
    assert_equal 0o600, File.stat(@path).mode & 0o777
    invoke('seed', failure: 'fail-seed')
    @response['Content-Type'] = 'application/json'
    @response['Link'] = 'first'
    @response.add_field('Link', 'second')
    @response['X-Next-Page'] = ''
    @response['Set-Cookie'] = 'private'
    @response['X-Internal'] = 'private'
    result = JSON.parse(invoke('read', *GET))
    assert_equal ['GET', TARGET, '127.0.0.1:3457', 'reader-key', nil],
                 [@req.method, @req.path, @req['Host'], @req['Private-Token'], @req['Cookie']]
    fields = { 'content-type' => 'application/json', 'link' => %w[first second], 'x-next-page' => '' }
    assert_equal({ 'status' => 200, 'headers' => fields, 'body' => [{ 'name' => 'main' }],
                   'transport' => true, 'fixture_ok' => true, 'effects' => [] }, result)
    assert_equal "ready\n", invoke('finish')
    refute File.exist?(@path)
    assert_equal %i[create check request check check], @events
  end

  def test_anonymous_head_and_outsider_do_not_follow_redirects
    @side = 'forge'
    invoke('seed')
    @chunks = []
    @response = Net::HTTPFound.new('1.1', '302', 'Found')
    @response['Location'] = '/elsewhere'
    result = JSON.parse(invoke('read', *HEAD))
    assert_equal ['HEAD', '127.0.0.1:18450', nil], [@req.method, @req['Host'], @req['Private-Token']]
    assert_equal [302, { 'location' => '/elsewhere' }, nil], result.values_at('status', 'headers', 'body')
    @chunks = ['{"message":"missing"}']
    @response = Net::HTTPNotFound.new('1.1', '404', 'Not Found')
    assert_equal 404, JSON.parse(invoke('read', 'outsider', 'GET', TARGET))['status']
    assert_equal 'other-key', @req['Private-Token']
    assert_equal %i[create check request check request check], @events
  end

  def test_only_exact_planned_reads
    invoke('seed')
    [['owner', 'GET', TARGET], ['reporter', 'HEAD', TARGET], ['reporter', 'GET', TARGET + '?q=1'],
     ['reporter', 'POST', TARGET], ['anonymous', 'GET', TARGET]].each do |args|
      invoke('read', *args, failure: 'fail-read')
    end
    assert_equal %i[create check], @events
  end

  def test_user_commands_are_fixed_owner_reads_with_minimal_output
    %w[ce forge].each do |side|
      @side = side
      invoke('seed')
      assert_equal @state['names'], JSON.parse(invoke('user', 'names'))
      assert_equal :check, @events.last
      @response['Location'] = '/private'
      @response['Set-Cookie'] = 'private'
      actor = { 'id' => 1, 'username' => OWNER, 'email' => 'private', 'secret' => 'owner-key' }
      projection = { 'username' => OWNER }
      [
        ['identity', '/api/v4/user', actor, projection],
        ['list', '/api/v4/users', [actor], nil],
        ['known', "/api/v4/users?username=#{OWNER}", [actor], [projection]],
        ['absent', "/api/v4/users?username=#{ABSENT}", [], []]
      ].each do |operation, target, body, projected|
        @chunks = [JSON.generate(body)]
        result = JSON.parse(invoke('user', operation))
        assert_equal({ 'status' => 200, 'body' => projected, 'transport' => true,
                       'fixture_ok' => true, 'effects' => [] }, result)
        assert_equal ['GET', target, 'owner-key', nil], [@req.method, @req.path, @req['Private-Token'], @req['Cookie']]
        assert_equal %i[request check], @events.last(2)
      end
      invoke('finish')
    end
  end

  def test_git_is_limited_to_reporter_and_fixed_operations
    invoke('seed')
    [[], ['push'], ['--version'], %w[refs owner], %w[clone url], %w[tool extra]].each do |args|
      invoke('git', *args, failure: 'fail-git')
    end
    assert_equal %i[create check], @events
    reporter = 'iid0123456789abreporter'
    actor = { 'id' => 2, 'username' => reporter, 'state' => 'active' }
    RestSeed.stub(:git_probe, ->(*) { flunk 'Git called for an unverified reporter' }) do
      [{ 'id' => 1 }, { 'id' => 2.0 }, { 'username' => OWNER }, { 'username' => 'other' },
       { 'state' => 'blocked' }, { 'is_admin' => true }].each do |change|
        @chunks = [JSON.generate(actor.merge(change))]
        invoke('git', 'clone', failure: 'fail-git')
        assert_equal ['GET', '/api/v4/user', 'reader-key'], [@req.method, @req.path, @req['Private-Token']]
        assert_equal %i[request check], @events.last(2)
      end
    end
  end

  def test_git_keeps_actual_exit_and_discards_output_on_failure
    invoke('seed')
    @chunks = ['{"id":2,"username":"iid0123456789abreporter","state":"active"}']
    version = '2.51.0.gl1'
    status = Struct.new(:success?, :exitstatus)
    capture = lambda do |*args|
      if args.include?('--version')
        ["git version #{version}\n", 'private', status.new(true, 0)]
      else
        ['private-output', 'private-error', status.new(false, 128)]
      end
    end
    RestSeed.stub(:git_path, __FILE__) do
      Open3.stub(:capture3, capture) do
        tool = JSON.parse(invoke('git', 'tool'))
        assert_equal({ 'version' => version, 'sha256' => Digest::SHA256.file(__FILE__).hexdigest }, tool)
        %w[refs clone].each do |operation|
          result = JSON.parse(invoke('git', operation))
          assert_equal({ 'tool' => tool, 'exit' => 128, 'branch' => nil, 'origin_head' => nil, 'head' => nil, 'main' => nil,
                         'zulu' => nil, 'ref_count' => 0, 'tree' => nil }, result)
          assert_equal %i[request check], @events.last(2)
        end
        version = '2.51.0 private'
        invoke('git', 'tool', failure: 'fail-git')
        assert_equal %i[request check], @events.last(2)
        version = '2.51.0.gl1'
        @valid = false
        invoke('git', 'refs', failure: 'fail-observer')
      end
    end
  end

  def test_user_refuses_extra_arguments_and_invalid_private_names_before_http
    invoke('seed')
    [[], ['owner'], ['/api/v4/users'], %w[list GET], %w[known outsider], %w[names extra]].each do |args|
      invoke('user', *args, failure: 'fail-user')
    end
    [['owner', 'other'], ['owner', OWNER + '&x=1'], ['absent', OWNER], ['absent', '0' * 19],
     ['absent', ABSENT + '#fragment'], ['absent', nil]].each do |key, value|
      state = @state.merge('names' => @state['names'].merge(key => value))
      File.write(@path, JSON.generate(state))
      invoke('user', 'names', failure: 'fail-user')
      invoke('user', 'known', failure: 'fail-user')
    end
    assert_equal %i[create check], @events
  end

  def test_user_observer_failure_and_wrong_identity_never_expose_response
    invoke('seed')
    [1.0, 3, nil].each do |id|
      @chunks = [JSON.generate('id' => id, 'username' => OWNER, 'email' => 'private')]
      invoke('user', 'identity', failure: 'fail-user')
      assert_equal %i[request check], @events.last(2)
    end
    @chunks = [JSON.generate([{ 'username' => 'other-key' }])]
    invoke('user', 'known', failure: 'fail-user')
    @chunks = ['{"username":"private","username":"other"}']
    invoke('user', 'known', failure: 'fail-user')
    assert_equal %i[request check], @events.last(2)
    @valid = false
    @chunks = ['[]']
    invoke('user', 'absent', failure: 'fail-observer')
    invoke('user', 'names', failure: 'fail-observer')
  end

  def test_user_filter_drops_malformed_shapes_without_changing_status
    invoke('seed')
    @response = Net::HTTPForbidden.new('1.1', '403', 'Forbidden')
    [nil, false, { 'message' => 'private' }, [nil], [{ 'username' => {} }],
     [{ 'username' => OWNER }, { 'email' => 'private' }]].each do |body|
      @chunks = [JSON.generate(body)]
      assert_equal [403, nil], JSON.parse(invoke('user', 'absent')).values_at('status', 'body')
    end
  end

  def test_failure_does_not_export_private_data
    invoke('seed')
    [['{'], ['true'], ['{"name":"reader-key"}'],
     ['[' + ' ' * (256 * 1024 - 1), ']']].each do |chunks|
      @chunks = chunks
      invoke('read', *GET, failure: 'fail-read')
      assert_equal %i[request check], @events.last(2)
    end
    @chunks = ['[' + ' ' * (256 * 1024 - 2), ']']
    assert_equal [], JSON.parse(invoke('read', *GET)).fetch('body')
  end

  def test_duplicate_keys_in_responses_and_saved_state
    invoke('seed')
    ['{"a":1,"a":2}', '[{"data":{"a":1,"\u0061":2}}]'].each do |body|
      @chunks = [body]
      invoke('read', *GET, failure: 'fail-read')
      assert_equal %i[request check], @events.last(2)
    end
    File.write(@path, File.read(@path).sub('{', '{"project":17,'))
    invoke('read', *GET, failure: 'fail-read')
    assert_equal 2, @events.count(:request)
  end

  def test_every_phase_requires_observer_confirmation
    @valid = false
    invoke('seed', failure: 'fail-observer')
    refute File.exist?(@path)
    @valid = true
    invoke('seed')
    @valid = false
    invoke('read', *GET, failure: 'fail-observer')
    invoke('finish', failure: 'fail-observer')
    refute File.exist?(@path)
    assert_equal %i[create check create check request check check], @events
  end

  def test_only_known_seed_stages_reach_stderr
    @seed_stage = 'seed-push'
    invoke('seed', failure: 'seed-push')
    @seed_stage = "seed-push\nprivate"
    invoke('seed', failure: 'fail-seed')
    @seed_stage = 'observer-owner'
    invoke('seed', failure: 'fail-seed')
    refute File.exist?(@path)
  end

  def test_only_known_observer_stages_reach_stderr
    invoke('seed')
    @observer_stage = 'observer-pipelines'
    invoke('read', *GET, failure: 'observer-pipelines')
    @observer_stage = 'observer-unknown'
    invoke('read', *GET, failure: 'fail-observer')
    @observer_stage = 'seed-ci'
    invoke('finish', failure: 'fail-observer')
    refute File.exist?(@path)
  end

  def test_refuses_linked_or_public_state
    File.symlink(@plan, @path)
    invoke('seed', failure: 'fail-seed')
    invoke('user', 'names', failure: 'fail-user')
    invoke('read', *GET, failure: 'fail-read')
    assert_empty @events
    File.unlink(@path)
    invoke('seed')
    File.chmod(0o644, @path)
    invoke('user', 'identity', failure: 'fail-user')
    invoke('read', *GET, failure: 'fail-read')
    invoke('finish', failure: 'fail-finish')
    assert_equal %i[create check], @events
  end
end
