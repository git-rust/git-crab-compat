require 'minitest/autorun'
require 'tmpdir'
require_relative 'project_fixture'

class ProjectFixtureTest < Minitest::Test
  class Accounts
    attr_reader :projects, :writes
    attr_accessor :overrides

    def initialize
      @projects, @writes, @overrides = {}, [], {}
      @ids = { 'owner-key' => 1, 'reporter-key' => 2, 'developer-key' => 3 }
    end

    def create(_side)
      { 'owner' => 'owner-key', 'reporter' => 'reporter-key', 'developer' => 'developer-key' }
    end

    def request(_side, token, method, path, body = nil)
      actor = @ids.fetch(token)
      return @overrides[[actor, path]] if @overrides.key?([actor, path])
      unless method == 'GET'
        raise unless actor == 1
        @writes << [method, path, body]
        return write(method, path, body)
      end
      return [200, { 'id' => actor }] if path == '/user'
      return [200, []] if path == '/groups'
      denied = @revoked && actor == 2
      return [200, denied ? [] : @projects.values.reverse] if path == '/projects'
      return [404, nil] if denied
      project = @projects.fetch(Integer(path.split('/')[2]))
      case path
      when %r{/members/all/2$}
        @revoked ? [404, nil] : [200, { 'id' => 2, 'access_level' => 20 }]
      when %r{/members/3$} then [200, { 'id' => 3, 'access_level' => 30 }]
      when %r{/issues$} then [200, [issue(project)]]
      when %r{/issues/1$} then [200, issue(project)]
      when %r{^/projects/\d+$} then [200, project]
      else raise
      end
    end

    def issue(project)
      { 'project_id' => project.fetch('id'), 'iid' => 1, 'title' => project.fetch('description') }
    end

    def write(method, path, body)
      if method == 'DELETE' && path == '/groups/8/members/2'
        @revoked = true
        return [204, nil]
      end
      raise unless method == 'POST'
      case path
      when '/groups'
        [201, body.merge('id' => body.key?('parent_id') ? 9 : 8)]
      when '/projects'
        id = @projects.size + 11
        @projects[id] = body.merge('id' => id, 'path_with_namespace' => "team/tools/#{body.fetch('path')}")
        [201, @projects[id]]
      when %r{/members$} then [201, body.merge('id' => body.fetch('user_id'))]
      when %r{/issues$} then [201, issue(@projects.fetch(Integer(path.split('/')[2])))]
      else raise
      end
    end
  end

  def fixture(side = 'ce')
    ProjectFixture.new(side, @api, @file)
  end

  def setup
    @api = Accounts.new
    @dir = Dir.mktmpdir
    @file = File.join(@dir, 'state')
  end

  def teardown
    File.unlink(@file) if File.exist?(@file)
    Dir.rmdir(@dir)
  end

  def test_seed_and_fresh_reads_after_revocation
    %w[ce forge].each do |side|
      @api = Accounts.new
      assert_equal 'ready', fixture(side).run('seed')
      assert_equal 0o600, File.stat(@file).mode & 0o777
      writes = @api.writes.dup
      assert_raises(Errno::EEXIST) { fixture(side).run('seed') }
      raw = fixture(side).run('reload')
      refute File.exist?(@file)
      refute_includes raw, '-key'
      data = JSON.parse(raw)
      assert_equal %w[before projects reloaded revoked users], data.keys.sort
      assert_equal({ 'owner' => 1, 'reporter' => 2, 'developer' => 3 }, data['users'])
      assert_equal writes, @api.writes
      assert_equal 8, writes[1].last['parent_id']
      assert_includes writes, ['POST', '/groups/8/members', { 'user_id' => 2, 'access_level' => 20 }]
      aliases = %w[alpha beta gamma delta]
      aliases.reverse! if side == 'forge'
      assert_equal aliases.zip(11..14).to_h, data['projects']
      data['projects'].each do |name, id|
        marker = "#{side}-origin-#{name}"
        assert_equal 9, @api.projects[id]['namespace_id']
        assert_includes writes, ['POST', "/projects/#{id}/members", { 'user_id' => 3, 'access_level' => 30 }]
        assert_includes writes, ['POST', "/projects/#{id}/issues", { 'title' => marker }]
        %w[before revoked reloaded].each do |phase|
          row = { 'project_id' => id, 'iid' => 1, 'marker' => marker, 'reporter' => phase == 'before' ? 200 : 404, 'developer' => 200 }
          assert_equal row, data.fetch(phase).fetch(name)
        end
      end
    end
  end

  def test_rejects_nonempty_side_before_writes
    @api.overrides[[1, '/projects']] = [200, [{ 'id' => 11 }]]
    assert_raises(RuntimeError) { fixture.run('seed') }
    assert_empty @api.writes
    refute File.exist?(@file)
  end

  def test_cli_reports_only_the_failed_stage
    {
      'accounts' => [1, '/user'],
      'groups' => [1, '/groups'],
      'projects' => [1, '/projects/11/issues'],
      'before' => [3, '/projects'],
      'revoked' => [1, '/groups/8/members/2'],
      'reload' => [1, '/user']
    }.each do |stage, key|
      @api = Accounts.new
      fixture.run('seed') if stage == 'reload'
      @api.overrides[key] = [500, 'private response']
      out, err = capture_io do
        failure = assert_raises(SystemExit) { fixture.cli(stage == 'reload' ? 'reload' : 'seed') }
        refute failure.success?
      end
      assert_empty out
      assert_equal "fail-#{stage}\n", err
      refute File.exist?(@file)
    end
  end

  def test_project_list_cannot_relabel_an_id
    fixture.run('seed')
    projects = @api.projects.values.map(&:dup)
    projects.first['path_with_namespace'] = 'team/tools/beta'
    @api.overrides[[3, '/projects']] = [200, projects]
    assert_raises(RuntimeError) { fixture.run('reload') }
    refute File.exist?(@file)
  end

  def test_not_found_accepts_empty_and_error_responses
    fixture.run('seed')
    @api.overrides[[1, '/projects/11/members/all/2']] = [404, { 'message' => '404 Member Not Found' }]
    @api.overrides[[2, '/projects/11']] = [404, { 'error' => 'No such project' }]
    @api.overrides[[2, '/projects/11/issues']] = [404, []]
    @api.overrides[[2, '/projects/11/issues/1']] = [404, 'Not found']
    assert_equal 404, JSON.parse(fixture.run('reload')).dig('reloaded', 'alpha', 'reporter')
  end

  def test_not_found_rejects_resource_data_without_printing_it
    issue = { 'project_id' => 11, 'iid' => 1, 'title' => 'example' }
    [[1, '/projects/11/members/all/2', { 'id' => 2, 'access_level' => 20 }],
     [2, '/projects/11', { 'id' => 11, 'path' => 'alpha' }],
     [2, '/projects/11/issues', [issue]],
     [2, '/projects/11/issues/1', issue],
     [2, '/projects/11/issues/1', { 'message' => 'Missing ce-origin-alpha' }]].each do |actor, path, body|
      @api = Accounts.new
      fixture.run('seed')
      @api.overrides[[actor, path]] = [404, body]
      out, err = capture_io { assert_raises(SystemExit) { fixture.cli('reload') } }
      assert_empty out
      assert_equal "fail-reload\n", err
      refute File.exist?(@file)
    end
  end

  def test_reload_checks_identity_roles_and_both_issue_views
    other = { 'iid' => 1, 'project_id' => 12, 'title' => 'ce-origin-alpha' }
    [[3, '/user', { 'id' => 4 }],
     [1, '/projects/11/members/3', { 'id' => 3, 'access_level' => 20 }],
     [2, '/projects/11/issues/1', other],
     [3, '/projects/11/issues', [other]],
     [3, '/projects/11/issues/1', other]].each do |actor, path, result|
      @api = Accounts.new
      fixture.run('seed')
      @api.overrides[[actor, path]] = [200, result]
      assert_raises(RuntimeError) { fixture.run('reload') }
      refute File.exist?(@file)
    end
  end
end
