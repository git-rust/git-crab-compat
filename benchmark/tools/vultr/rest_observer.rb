require_relative 'project_accounts'
require_relative 'rest_seed'

module RestObserver
  module_function

  def check(side, state)
    yield 'observer-owner' if block_given?
    raise unless %w[ce forge].include?(side)

    actor_ids = state.fetch('ids').values_at('owner', 'reporter', 'outsider')
    owner, reporter, outsider = actor_ids
    project = state.fetch('project')
    commit = state.fetch('commit')
    token = state.fetch('tokens').fetch('owner')
    raise unless actor_ids.uniq.size == 3 && [*actor_ids, project].all? { |id| id.is_a?(Integer) && id.positive? }
    raise unless commit.is_a?(String) && commit.match?(/\A[0-9a-f]{40}\z/)
    raise unless token.is_a?(String) && token.match?(/\A\S+\z/)

    identity = read(side, token, '/user')
    username = identity.fetch('username')
    raise unless identity.fetch('id').eql?(owner) && username.is_a?(String) && username.match?(/\A[0-9A-Za-z_.-]+\z/)

    yield 'observer-project' if block_given?
    path = "/projects/#{project}"
    fields = %w[
      id visibility path_with_namespace default_branch repository_access_level merge_requests_access_level builds_access_level
    ]
    expected_project = [project, 'private', 'swap-lab/sample', 'main', 'enabled', 'enabled', 'enabled']
    raise unless read(side, token, path).values_at(*fields).eql?(expected_project)

    yield 'observer-reporter' if block_given?
    grant = read(side, token, "#{path}/members/all/#{reporter}")
    raise unless grant.values_at('id', 'access_level').eql?([reporter, 20])

    yield 'observer-outsider' if block_given?
    status, = ProjectAccounts.request(side, token, 'GET', "#{path}/members/all/#{outsider}")
    raise unless status.eql?(404)

    resources = {
      'observer-tags' => 'repository/tags',
      'observer-pipelines' => 'pipelines',
      'observer-children' => 'pipelines?source=parent_pipeline',
      'observer-mrs' => 'merge_requests',
      'observer-comments' => "repository/commits/#{commit}/comments"
    }
    resources.each do |stage, resource|
      yield stage if block_given?
      raise unless read(side, token, "#{path}/#{resource}").eql?([])
    end

    yield 'observer-refs' if block_given?
    refs = RestSeed.refs(side, username, token)
    expected_refs = [
      "ref: refs/heads/main\tHEAD", "#{commit}\tHEAD",
      "#{commit}\trefs/heads/main", "#{commit}\trefs/heads/zulu"
    ]
    raise unless refs.lines(chomp: true).sort == expected_refs.sort

    true
  rescue StandardError
    raise 'rest_observer', cause: nil
  end

  def read(side, token, path)
    status, body = ProjectAccounts.request(side, token, 'GET', path)
    raise unless status.eql?(200)

    body
  end
  private_class_method :read
end
