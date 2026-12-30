require 'json'

class ProjectFixture
  PROJECTS = %w[alpha beta gamma delta].freeze
  ROLES = %w[owner reporter developer].freeze

  def initialize(side, accounts, path = nil)
    root = { 'ce' => '/etc/gitlab', 'forge' => '/lab' }.fetch(side)
    @side, @accounts, @path = side, accounts, path || "#{root}/.project-iids.json"
  end

  def cli(phase)
    puts run(phase)
  rescue StandardError
    warn @failure || 'project_fixture'
    exit 1
  end

  def run(phase)
    case phase
    when 'seed'
      File.open(@path, 'wx', 0o600) do |file|
        file.write(JSON.generate(seed))
      rescue StandardError
        File.unlink(@path)
        raise
      end
      'ready'
    when 'reload'
      @failure = 'fail-reload'
      File.open(@path, File::RDONLY | File::NOFOLLOW) do |file|
        File.unlink(@path)
        stat = file.stat
        raise unless stat.file? && stat.owned? && (stat.mode & 0o777) == 0o600
        side, @tokens, @users, @projects, before, revoked = JSON.parse(file.read)
        raise unless side == @side && identities.eql?(@users)
        reloaded = observe(404)
        raise unless revoked.eql?(reloaded) && before.eql?(reloaded.transform_values { |r| r.merge('reporter' => 200) })
        JSON.generate(users: @users, projects: @projects, before: before, revoked: revoked, reloaded: reloaded)
      end
    else raise
    end
  end

  private

  def request(role, method, path, expected, body = nil)
    status, data = @accounts.request(@side, @tokens.fetch(role), method, path, body)
    raise unless status.eql?(expected)
    check_not_found(data) if status == 404
    [status, data]
  end

  def check_not_found(data)
    return if data.nil? || data == []
    data = { 'message' => data } if data.is_a?(String)
    raise unless data.is_a?(Hash)
    data.each do |key, text|
      raise unless %w[message error error_description].include?(key) && text.is_a?(String)
      raise if PROJECTS.any? { |name| text.include?(marker(name)) }
    end
  end

  def post(path, body)
    request('owner', 'POST', path, 201, body).last
  end

  def id(record)
    value = record.fetch('id')
    raise unless value.is_a?(Integer) && value.positive?
    value
  end

  def identities
    users = ROLES.to_h { |role| [role, id(request(role, 'GET', '/user', 200).last)] }
    raise unless users.values.uniq.size == ROLES.size
    users
  end

  def marker(name)
    "#{@side}-origin-#{name}"
  end

  def check_issue(issue, pid, name)
    raise unless issue.values_at('project_id', 'iid', 'title').eql?([pid, 1, marker(name)])
  end

  def check_project(project, pid, name)
    fields = project.values_at('id', 'visibility', 'path_with_namespace', 'description')
    raise unless fields.eql?([pid, 'private', "team/tools/#{name}", marker(name)])
  end

  def seed
    @failure = 'fail-accounts'
    @tokens = @accounts.create(@side)
    @users = identities
    @failure = 'fail-groups'
    %w[/groups /projects].each { |path| raise unless request('owner', 'GET', path, 200).last == [] }
    root = post('/groups', 'name' => 'team', 'path' => 'team', 'visibility' => 'private')
    group = post('/groups', 'name' => 'tools', 'path' => 'tools', 'visibility' => 'private', 'parent_id' => id(root))
    raise unless [root, group].all? { |g| g['visibility'] == 'private' } && group['parent_id'].eql?(id(root))
    members = "/groups/#{id(root)}/members"
    post(members, 'user_id' => @users['reporter'], 'access_level' => 20)
    @failure = 'fail-projects'
    order = @side == 'ce' ? PROJECTS : PROJECTS.reverse
    @projects = order.to_h do |name|
      project = post('/projects', 'name' => name, 'path' => name, 'namespace_id' => id(group),
                     'description' => marker(name), 'visibility' => 'private')
      pid = id(project)
      post("/projects/#{pid}/members", 'user_id' => @users['developer'], 'access_level' => 30)
      check_issue(post("/projects/#{pid}/issues", 'title' => marker(name)), pid, name)
      [name, pid]
    end
    @failure = 'fail-before'
    before = observe(200)
    @failure = 'fail-revoked'
    request('owner', 'DELETE', "#{members}/#{@users['reporter']}", 204)
    [@side, @tokens, @users, @projects, before, observe(404)]
  end

  def observe(reporter)
    raise unless @projects.keys.sort == PROJECTS.sort && @projects.values.uniq.size == PROJECTS.size
    ROLES.each do |role|
      projects = request(role, 'GET', '/projects', 200).last
      expected = role == 'reporter' && reporter == 404 ? [] : @projects.values.sort
      raise unless projects.is_a?(Array) && projects.map { |project| id(project) }.sort.eql?(expected)
      projects.each { |project| check_project(project, project['id'], @projects.key(project['id'])) }
    end
    @projects.to_h do |name, pid|
      path = "/projects/#{pid}"
      inherited = request('owner', 'GET', "#{path}/members/all/#{@users['reporter']}", reporter).last
      raise if reporter == 200 && !inherited.values_at('id', 'access_level').eql?([@users['reporter'], 20])
      direct = request('owner', 'GET', "#{path}/members/#{@users['developer']}", 200).last
      raise unless direct.values_at('id', 'access_level').eql?([@users['developer'], 30])
      row = {}
      ROLES.each do |role|
        expected = role == 'reporter' ? reporter : 200
        project = request(role, 'GET', path, expected).last
        list = request(role, 'GET', "#{path}/issues", expected).last
        status, issue = request(role, 'GET', "#{path}/issues/1", expected)
        row[role] = status unless role == 'owner'
        next if status == 404

        check_project(project, pid, name)
        raise unless list.is_a?(Array) && list.size == 1
        check_issue(list.first, pid, name)
        check_issue(issue, pid, name)
        row.merge!('project_id' => issue['project_id'], 'iid' => issue['iid'], 'marker' => issue['title'])
      end
      [name, row]
    end
  end
end

if $PROGRAM_NAME == __FILE__
  begin
    require_relative 'project_accounts'
    raise unless ARGV.size == 2
    ProjectFixture.new(ARGV[0], ProjectAccounts).cli(ARGV[1])
  rescue StandardError, LoadError
    abort 'project_fixture'
  end
end
