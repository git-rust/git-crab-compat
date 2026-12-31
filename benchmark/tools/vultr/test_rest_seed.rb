require 'minitest/autorun'
require_relative 'rest_seed'

class RestSeedTest < Minitest::Test
  COMMIT = '8435a507ac234293fcf1488a4c75543444bb79c6'.freeze
  TOKENS = { 'owner' => 'fake-owner', 'reporter' => 'fake-reader', 'developer' => 'fake-nonmember' }.freeze
  OWNER = 'iid0123456789abowner'.freeze
  Status = Struct.new(:success?)

  def setup
    @commands = []
    @flags = []
  end

  def api(side, token, method, path, body)
    assert_equal @side, side
    assert_equal TOKENS['owner'], token unless path == '/user'
    case [method, path]
    when ['GET', '/user']
      id = TOKENS.values.index(token) + 1
      username = { 1 => @owner || OWNER, 2 => @reporter || 'user2', 3 => 'user3' }.fetch(id)
      [200, { 'id' => id, 'username' => username }]
    when ['GET', '/groups'], ['GET', '/projects']
      [200, @populated ? [{}] : []]
    when ['POST', '/groups']
      assert_equal %w[swap-lab private], body.values_at('path', 'visibility')
      [201, body.merge('id' => 17)]
    when ['POST', '/projects']
      assert_equal [17, 'sample', 'private', 'main', false, false, 'disabled'],
                   body.values_at('namespace_id', 'path', 'visibility', 'default_branch',
                                  'initialize_with_readme', 'auto_devops_enabled', 'builds_access_level')
      assert_equal %w[enabled enabled], body.values_at('repository_access_level', 'merge_requests_access_level')
      [201, body.merge('id' => 31, 'path_with_namespace' => 'swap-lab/sample')]
    when ['PUT', '/projects/31']
      assert_equal({ 'builds_access_level' => 'enabled' }, body)
      assert @commands.any? { |args| args.include?('push') }
      assert_includes @commands.last, 'ls-remote'
      @enabled = true
      [@ci_status || 200, { 'id' => 31, 'builds_access_level' => @ci_result || 'enabled' }]
    when ['POST', '/projects/31/members']
      assert_equal({ 'user_id' => 2, 'access_level' => 20 }, body)
      [201, { 'id' => 2, 'access_level' => 20 }]
    when ['GET', '/projects/31/members/all']
      [200, [{ 'id' => 1, 'access_level' => 50 }, { 'id' => 2, 'access_level' => 20 }] + (@extra || [])]
    else
      flunk "unexpected request #{method} #{path}"
    end
  end

  def capture(*args)
    opts = args.pop
    if args.first == '/opt/gitlab/bin/gitlab-rails'
      assert_equal %w[runner -], args.drop(1)
      @flags << opts.fetch(:stdin_data)
      return ['', '', Status.new(!@flag_failure)]
    end
    env = args.shift
    assert_equal '/opt/gitlab/embedded/bin/git', args.shift
    assert opts.fetch(:unsetenv_others)
    assert_equal [], args.grep(/fake-|Authorization:/)
    @commands << args
    if args.include?('push') || args.include?('ls-remote')
      port = @side == 'ce' ? 8080 : 18450
      assert_includes args, "http://127.0.0.1:#{port}/swap-lab/sample.git"
      assert_includes args, 'http.followRedirects=false'
      assert_equal 'http.extraHeader', env.fetch('GIT_CONFIG_KEY_0')
      assert_equal "Authorization: Basic #{Base64.strict_encode64("#{OWNER}:fake-owner")}", env.fetch('GIT_CONFIG_VALUE_0')
    elsif args.include?('commit')
      %w[AUTHOR COMMITTER].each do |role|
        assert_equal '2024-01-01T00:00:00Z', env.fetch("GIT_#{role}_DATE")
      end
      assert_includes args, 'T02 branch fixture [skip ci]'
    end
    out = if args.include?('ls-remote')
            "ref: refs/heads/main\tHEAD\n#{COMMIT}\tHEAD\n#{COMMIT}\trefs/heads/main\n#{@remote_commit || COMMIT}\trefs/heads/zulu\n"
          elsif args.include?('rev-parse')
            @commit || COMMIT
          else
            ''
          end
    [out, 'private diagnostic', Status.new(!(@push_failure && args.include?('push')))]
  end

  def seed(side, &progress)
    @side = side
    ProjectAccounts.stub(:create, TOKENS) do
      ProjectAccounts.stub(:request, method(:api)) do
        Open3.stub(:capture3, method(:capture)) do
          Dir.stub(:mktmpdir, ->(*, &run) { run.call('/tmp/synthetic') }) do
            RestSeed.stub(:git_path, '/opt/gitlab/embedded/bin/git') { RestSeed.create(side, &progress) }
          end
        end
      end
    end
  end

  def test_same_commit_and_separate_grants_on_both_origins
    %w[ce forge].each do |side|
      result = SecureRandom.stub(:hex, lambda { |bytes|
        assert_equal 10, bytes
        'a' * 20
      }) { seed(side) }
      assert_equal({ 'tokens' => { 'owner' => 'fake-owner', 'reporter' => 'fake-reader', 'outsider' => 'fake-nonmember' },
                     'ids' => { 'owner' => 1, 'reporter' => 2, 'outsider' => 3 },
                     'names' => { 'owner' => OWNER, 'absent' => 'a' * 20 },
                     'project' => 31, 'commit' => COMMIT }, result)
      assert @commands.any? { |args| args.include?('push') && args.include?('--atomic') && args.last(2) == %w[main zulu] }
      assert @commands.any? { |args| args.include?('ls-remote') && args.include?('--symref') }
      @commands.clear
    end
    assert_equal 1, @flags.size
    script = @flags.first
    assert_includes script, 'Project.find(31)'
    %w[use_new_branches_finder_api branch_list_keyset_pagination only_positive_pagination_values].each do |flag|
      assert_includes script, "Feature.#{flag.start_with?('only') ? 'enable' : 'disable'}(:#{flag})"
      assert_includes script, "Feature.enabled?(:#{flag}, project)"
    end
  end

  def test_invalid_user_names_stop_before_project_creation
    @owner = 'not-a-fixture-owner'
    assert_raises(RuntimeError) { seed('ce') }
    @owner = OWNER
    SecureRandom.stub(:hex, OWNER) { assert_raises(RuntimeError) { seed('forge') } }
    @reporter = 'b' * 20
    SecureRandom.stub(:hex, @reporter) { assert_raises(RuntimeError) { seed('ce') } }
    assert_empty @commands
    assert_empty @flags
  end

  def test_ci_is_enabled_only_after_push_and_verified_refs
    %w[ce forge].each do |side|
      stages = []
      @enabled = false
      seed(side) { |stage| stages << stage }
      assert @enabled
      expected = %w[seed-accounts seed-actors seed-empty seed-group seed-project seed-grant]
      expected << 'seed-flags' if side == 'ce'
      assert_equal expected + %w[seed-git seed-push seed-refs seed-ci], stages
      @commands.clear
    end
  end

  def test_refuses_failed_or_ineffective_ci_enable
    @ci_status = 403
    assert_raises(RuntimeError) { seed('ce') }
    @ci_status = 200
    @ci_result = 'disabled'
    assert_raises(RuntimeError) { seed('forge') }
  end

  def test_rejects_reuse_and_outsider_membership
    @populated = true
    assert_raises(RuntimeError) { seed('ce') }
    @populated = false
    @extra = [{ 'id' => 3, 'access_level' => 10 }]
    assert_raises(RuntimeError) { seed('forge') }
    assert_empty @commands
  end

  def test_aborts_before_push_for_bad_flags_or_unexpected_commit
    @flag_failure = true
    assert_raises(RuntimeError) { seed('ce') }
    @commit = 'f' * 40
    assert_raises(RuntimeError) { seed('forge') }
    refute @commands.any? { |args| args.include?('push') }
  end

  def test_rejects_mismatched_remote_tip
    @remote_commit = 'c' * 40
    stages = []
    assert_raises(RuntimeError) { seed('forge') { |stage| stages << stage } }
    assert_equal 'seed-refs', stages.last
    refute @enabled
  end

  def test_git_fallback_ignores_transport_helpers
    bin = '/opt/gitlab/embedded/bin'
    candidates = ["#{bin}/gitaly-git-http-backend", "#{bin}/gitaly-git-v2.52"]
    Dir.stub(:glob, ->(glob) { glob.start_with?(bin) ? candidates : [] }) do
      File.stub(:file?, ->(path) { candidates.include?(path) }) do
        File.stub(:executable?, true) { assert_equal candidates.last, RestSeed.git_path }
      end
    end
  end

  def test_failed_push_does_not_expose_diagnostics
    @push_failure = true
    error = assert_raises(RuntimeError) { seed('forge') }
    refute_match(/private diagnostic|fake-owner/, error.message)
  end
end
